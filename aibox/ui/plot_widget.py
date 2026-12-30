"""Theme-aware, read-only plot of the UART's bounded sample window."""
from math import isfinite, sin, cos, pi

from PySide6.QtCore import QPointF, QRectF, Qt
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
    """Use sample indices rather than implying a fixed interval between UART lines."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._model = None
        self.preview = None
        self._pointer = None
        self.setMouseTracking(True)
        self.setMinimumHeight(180)
        self.setAccessibleName('多通道曲线，横轴为窗口内的采样序号')

    def set_model(self, model):
        self._model = model
        self.update()

    def set_preview(self, enabled):
        self.preview = _example_series() if enabled else None
        self._pointer = None
        self.update()

    def refresh(self):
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
        series = [(name, tuple(values)) for name, values in data.items()]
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
        area = QRectF(self.rect()).adjusted(72, 68, -28, -40)
        if area.width() <= 0 or area.height() <= 0:
            p.end()
            return

        def point(i, v):
            x = area.right() if n < 2 else area.left() + area.width() * i / (n - 1)
            return QPointF(x, area.bottom() - area.height() * ((v / scale - low) / (high - low)))

        p.setPen(QPen(QColor(c['line']), 1, Qt.DashLine))
        for i in range(5):
            y = area.top() + area.height() * i / 4
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        indices = sorted({round((n - 1) * i / 5) for i in range(6)})
        for i in indices:
            x = point(i, 0).x()
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        p.setPen(QColor(c['muted']))
        for i in range(5):
            y = area.top() + area.height() * i / 4
            value = (high - (high - low) * i / 4) * scale
            p.drawText(QRectF(2, y - 10, 59, 20), Qt.AlignVCenter | Qt.AlignRight, f'{value:.4g}')
        for i in indices:
            p.drawText(QRectF(point(i, 0).x() - 23, area.bottom() + 8, 46, 20), Qt.AlignCenter, str(i + 1))

        hovering = self._pointer is not None and area.contains(self._pointer)
        focus = round((self._pointer.x() - area.left()) * (n - 1) / area.width()) if hovering else n - 1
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
        caption = f'采样点 {focus + 1} / {n}' if hovering else f'最新值  ·  {n} 个采样点'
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
