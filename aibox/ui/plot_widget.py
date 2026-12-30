"""Theme-aware, read-only plot of the UART's bounded sample window."""
from math import isfinite, sin, cos, pi

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from aibox.ui.theme import colors


_CHANNELS = ('rx', 'violet', 'tx', 'accent', 'error', 'ok')


def _example_series():
    """An explicit static preview. It never enters the live model or device logs."""
    series = {'AIN0 / mV': [], 'AIN1 / mV': [], 'AIN2 / mV': []}
    for i in range(320):
        t = i * pi / 80
        series['AIN0 / mV'].append(round(1750 + 420 * sin(2 * t) + 100 * cos(7 * t) + 18 * sin(32 * t)))
        series['AIN1 / mV'].append(round(1230 + 350 * cos(t + .5) + 100 * sin(4 * t + .2)))
        series['AIN2 / mV'].append(round(610 + 300 * ((i // 40) % 2) + 25 * sin(15 * t)))
    return series


class PlotWidget(QWidget):
    """Plot actual arrival times. Sample index is the fallback for tied times."""
    measured = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._model = None
        self.preview = None
        self._pointer = None
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.setAccessibleName('串口曲线，滚轮缩放，左键游标 A，右键游标 B')
        self.reset_view()

    def set_model(self, model):
        self._model = model
        self.update()

    def set_preview(self, enabled):
        self.preview = _example_series() if enabled else None
        self.reset_view()

    def reset_view(self):
        self.zoom = 1.0
        self._left = 0.0
        self._cursors = {}
        self._pointer = None
        self.measured.emit('')
        self.update()

    def _window(self):
        if self.preview is not None:
            times = [i / 100 for i in range(320)]
            total = len(times)
        elif self._model is not None:
            times, total = list(self._model.times), self._model.total
        else:
            return [], 0, 0
        size = min(len(times), max(2, round(len(times) / self.zoom)))
        first = min(max(0, round(len(times) * self._left)), len(times) - size)
        return times[first:first + size], first, total - len(times) + first + 1

    def _area(self):
        return QRectF(self.rect()).adjusted(72, 68, -42, -40)

    def _nearest(self, x, times):
        area = self._area()
        position = min(1., max(0., (x - area.left()) / max(area.width(), 1)))
        if times[-1] == times[0]:
            return round(position * (len(times) - 1))
        stamp = times[0] + position * (times[-1] - times[0])
        return min(range(len(times)), key=lambda i: abs(times[i] - stamp))

    def wheelEvent(self, event):
        times, first, _ = self._window()
        if len(times) < 2 or not event.angleDelta().y():
            event.ignore()
            return
        size = 320 if self.preview is not None else len(self._model.times)
        old = self.zoom
        self.zoom = max(1., min(size / 2, old * (1.5 if event.angleDelta().y() > 0 else 1 / 1.5)))
        fraction = self._nearest(event.position().x(), times) / (len(times) - 1)
        self._left = min(1 - 1 / self.zoom, max(0., first / size + fraction * (1 / old - 1 / self.zoom)))
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        times, _, start = self._window()
        button = event.button()
        if not times or not self._area().contains(event.position()) or button not in (Qt.LeftButton, Qt.RightButton):
            return super().mousePressEvent(event)
        name = 'A' if button == Qt.LeftButton else 'B'
        self._cursors[name] = start + self._nearest(event.position().x(), times)
        self._show_measurement()
        self.update()

    def _show_measurement(self):
        if not self._cursors:
            return
        model = self._model
        if self.preview is None and min(self._cursors.values()) <= model.total - len(model.times):
            self._cursors.clear()
            self.measured.emit('游标所在样本已移出采样窗口')
            return
        if len(self._cursors) < 2:
            self.measured.emit('左键放置 A，右键放置 B')
            return
        a, b = self._cursors['A'], self._cursors['B']
        if self.preview is not None:
            dt = (b - a) / 100
            delta = {name: values[b - 1] - values[a - 1] for name, values in self.preview.items()}
        else:
            offset = model.total - len(model.times) + 1
            result = model.measure(a - offset, b - offset)
            dt, delta = result['delta_s'], result['delta']
        parts = [f'B − A    Δt {dt:.6g} s']
        for key, value in delta.items():
            parts.append(f'Δ{key} {value:.6g}' if value is not None else f'Δ{key} 超出范围')
        self.measured.emit('    ·    '.join(parts))

    def refresh(self):
        self._show_measurement()
        self.update()

    def leaveEvent(self, event):
        self._pointer = None
        self.update()

    def mouseMoveEvent(self, event):
        self._pointer = event.position()
        self.update()

    def paintEvent(self, event):
        c = colors(self)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor(c['line']))
        p.setBrush(QColor(c['panel']))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 10, 10)
        data = self.preview if self.preview is not None else (self._model.channels if self._model else {})
        times, first, start = self._window()
        series = [(name, tuple(values)[first:first + len(times)]) for name, values in data.items()]
        available = [v for _, values in series for v in values if isfinite(v)]
        if not available:
            p.setPen(QColor(c['muted']))
            message = '等待接收数据匹配提取规则' if series else '输入正则表达式后启动采样，或点击「示例波形」预览'
            p.drawText(self.rect(), Qt.AlignCenter, message)
            p.end()
            return
        n = max(len(values) for _, values in series)
        low, high = min(available), max(available)
        # Normalization avoids overflowing when the device sends extreme floats.
        scale = max(abs(low), abs(high)) or 1
        low, high = low / scale, high / scale
        pad = (high - low) * .1 or 1 / scale
        if not isfinite(pad):
            pad = 1
        low -= pad
        high += pad
        area = self._area()
        span = times[-1] - times[0]
        if area.width() <= 0 or area.height() <= 0:
            p.end()
            return

        def point(i, v):
            fraction = (times[i] - times[0]) / span if span > 0 else i / max(n - 1, 1)
            x = area.right() if n < 2 else area.left() + area.width() * fraction
            return QPointF(x, area.bottom() - area.height() * ((v / scale - low) / (high - low)))

        p.setPen(QPen(QColor(c['line']), 1, Qt.DashLine))
        for i in range(5):
            y = area.top() + area.height() * i / 4
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        indices = []
        for i in sorted({round((n - 1) * j / 5) for j in range(6)}):
            if not indices or point(i, 0).x() - point(indices[-1], 0).x() >= 80:
                indices.append(i)
        for i in indices:
            x = point(i, 0).x()
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        p.setPen(QColor(c['muted']))
        for i in range(5):
            y = area.top() + area.height() * i / 4
            value = (high - (high - low) * i / 4) * scale
            p.drawText(QRectF(2, y - 10, 59, 20), Qt.AlignVCenter | Qt.AlignRight, f'{value:.4g}')
        for i in indices:
            tick = f'{times[i]:.5g} s' if span or n == 1 else f'#{start + i}'
            p.drawText(QRectF(point(i, 0).x() - 40, area.bottom() + 8, 80, 20), Qt.AlignCenter, tick)
        marks = dict(self._cursors)
        if self.preview is None and self._model.trigger_sample:
            marks['触发'] = self._model.trigger_sample
        for key, sample in marks.items():
            if start <= sample < start + n:
                x = point(sample - start, 0).x()
                p.setPen(QPen(QColor(c[{'A': 'accent', 'B': 'violet'}.get(key, 'error')]), 1.5, Qt.DashLine))
                p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
                p.drawText(QRectF(x - 20, area.top() - 22, 40, 20), Qt.AlignCenter, key)

        hovering = self._pointer is not None and area.contains(self._pointer)
        focus = self._nearest(self._pointer.x(), times) if hovering else n - 1
        if hovering:
            p.setPen(QPen(QColor(c['muted']), 1, Qt.DashLine))
            x = point(focus, 0).x()
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))

        p.setBrush(Qt.NoBrush)
        for index, (_, values) in enumerate(series):
            color = QColor(c[_CHANNELS[index % len(_CHANNELS)]])
            path = QPainterPath()
            connected = False
            for i, value in enumerate(values):
                if not isfinite(value):
                    connected = False
                    continue
                pt = point(i + n - len(values), value)
                if connected:
                    path.lineTo(pt)
                else:
                    path.moveTo(pt)
                connected = True
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(color, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
            j = focus + len(values) - n
            if 0 <= j < len(values) and isfinite(values[j]):
                p.setPen(QPen(QColor(c['panel']), 1.4))
                p.setBrush(color)
                p.drawEllipse(point(focus, values[j]), 4.5, 4.5)
        self._legend(p, c, series, n, focus, hovering)
        p.end()

    def _legend(self, p, c, series, n, focus, hovering):
        times, _, start = self._window()
        caption = f'#{start + focus}  ·  {times[focus]:.6g} s  ·  {self.zoom:.2g}×'
        if self.preview is not None:
            caption = '示例数据  ·  ' + caption
        p.setPen(QColor(c['violet' if self.preview is not None else 'muted']))
        p.drawText(self.rect().adjusted(0, 17, -20, 0), Qt.AlignRight | Qt.AlignTop, caption)
        limit = self.width() - p.fontMetrics().horizontalAdvance(caption) - 38
        x = 18
        font = QFont(p.font())
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        for i, (name, values) in enumerate(series):
            j = focus + len(values) - n
            value = f'{values[j]:.5g}' if 0 <= j < len(values) and isfinite(values[j]) else '—'
            tone = _CHANNELS[i % len(_CHANNELS)]
            name = p.fontMetrics().elidedText(name, Qt.ElideMiddle, 120)
            text = f'{name}    {value}'
            width = p.fontMetrics().horizontalAdvance(text) + 26
            if x + width > limit:
                p.setPen(QColor(c['muted']))
                p.drawText(x, 30, f'+{len(series) - i}')
                break
            box = QRectF(x, 12, width, 28)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c[tone + 'Soft']))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor(c[tone]))
            p.drawText(box, Qt.AlignCenter, text)
            x += width + 9
