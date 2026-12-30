"""Small, bounded views of the main UART. No port access or synthetic samples."""
from collections import deque
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from aibox.ui.theme import colors
from aibox.ui.workbench_visuals import icon_badge, set_button_icon


def label(text, **props):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    for key, value in props.items():
        widget.setProperty(key, value)
    return widget


def card():
    frame = QFrame()
    frame.setProperty('card', True)
    box = QVBoxLayout(frame)
    box.setContentsMargins(15, 12, 15, 12)
    box.setSpacing(8)
    return frame, box


def link(text, handler, glyph=None):
    button = QPushButton(text)
    button.setProperty('variant', 'link')
    if glyph:
        set_button_icon(button, glyph, tone='accent')
    button.clicked.connect(handler)
    return button


def shortcut_button(title, hint, glyph, tone):
    button = QPushButton()
    button.setProperty('variant', 'favorite')
    button.setMinimumHeight(62)
    button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    button.setAccessibleName(title)
    button.setToolTip(title + ' · ' + hint)
    box = QHBoxLayout(button)
    box.setContentsMargins(12, 6, 12, 6)
    box.setSpacing(10)
    box.addWidget(icon_badge(glyph, 35, tone))
    lines = QVBoxLayout()
    lines.setSpacing(1)
    lines.addWidget(label(title, heading=True))
    lines.addWidget(label(hint, muted=True))
    box.addLayout(lines, 1)
    box.addWidget(label('›', muted=True, heading=True))
    for child in button.findChildren(QLabel):
        child.setAttribute(Qt.WA_TransparentForMouseEvents)
    return button


class ConnectionStrip(QWidget):
    """Elide long endpoint names without interpreting them as HTML."""
    def __init__(self):
        super().__init__()
        self.entries = []
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(380, self.fontMetrics().height() + 10)

    def minimumSizeHint(self):
        return QSize(70, self.sizeHint().height())

    def text(self):
        return '   |   '.join(name for name, _ in self.entries)

    def set_entries(self, entries):
        if self.entries != entries:
            self.entries = entries
            self.setAccessibleName(self.text())
            self.setToolTip('<qt>' + escape(self.text()) + '</qt>')
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = colors(self)
        metrics = p.fontMetrics()
        gap = 16
        widths = [metrics.horizontalAdvance(name) + 14 for name, _ in self.entries]
        available = self.width() - gap * (len(widths) - 1)
        # Reclaim space from the longest endpoint first.
        for i in sorted(range(len(widths)), key=widths.__getitem__, reverse=True):
            widths[i] = max(min(widths[i], 56), widths[i] - max(0, sum(widths) - available))
        x = max(0, available - sum(widths))
        for (name, state), width in zip(self.entries, widths):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c[state or 'disabled']))
            p.drawEllipse(QPointF(x + 4, self.height() / 2), 3.5, 3.5)
            p.setPen(QColor(c[state or 'muted']))
            text = metrics.elidedText(name, Qt.ElideMiddle, width - 13)
            p.drawText(x + 13, 0, width - 13, self.height(), Qt.AlignVCenter, text)
            x += width + gap
        p.end()


def format_bytes(n):
    if n < 1024:
        return f'{n} B'
    if n < 1024**2:
        return f'{n / 1024:.1f} KB'
    return f'{n / 1024**2:.2f} MB'


class TrafficChart(QWidget):
    """Two series on the same scale, ending at the newest sample on the right."""
    LIMIT = 60

    def __init__(self, compact=False):
        super().__init__()
        self.compact = compact
        self.samples = deque(maxlen=self.LIMIT)
        self.setMinimumHeight(48 if compact else 78)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName('最近 60 秒串口接收和发送速率')
        self.setMouseTracking(True)
        self.hover = None

    def append(self, rx, tx):
        self.samples.append((rx, tx))
        self.update()

    def reset(self):
        self.samples.clear()
        self.update()

    def _area(self):
        if self.compact:
            return QRectF(self.rect()).adjusted(4, 5, -5, -5)
        return QRectF(self.rect()).adjusted(67, 8, -12, -23)

    def mouseMoveEvent(self, event):
        if self.compact:
            return
        area = self._area()
        if area.width() <= 0:
            return
        index = round((area.right() - event.position().x()) * (self.LIMIT - 1) / area.width())
        self.hover = index if 0 <= index < len(self.samples) else None
        self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.update()

    def paintEvent(self, event):
        c = colors(self)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        area = self._area()
        maximum = max((max(pair) for pair in self.samples), default=0)
        ceiling = max(2, 2 ** (maximum - 1).bit_length())
        step = area.width() / (self.LIMIT - 1)
        for i in range(3):
            y = area.top() + i * area.height() / 2
            p.setPen(QPen(QColor(c['line']), 1, Qt.DashLine if i < 2 else Qt.SolidLine))
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            if not self.compact and maximum:
                p.setPen(QColor(c['muted']))
                p.drawText(QRectF(0, y - 9, 60, 18), Qt.AlignVCenter | Qt.AlignRight,
                           format_bytes(int(ceiling * (2 - i) / 2)) + '/s')
        if not self.compact:
            for i, caption in enumerate(('60 秒前', '45 秒', '30 秒', '15 秒', '现在')):
                x = area.left() + area.width() * i / 4
                p.setPen(QColor(c['muted']))
                x = min(x - 19, self.width() - 39)
                p.drawText(QRectF(x, area.bottom() + 4, 39, 17), Qt.AlignCenter, caption)
        if not maximum:
            if not self.compact:
                p.setPen(QColor(c['muted']))
                # Blank out the middle grid line behind the idle message.
                rect = QRectF(0, 0, 178, 24)
                rect.moveCenter(area.center())
                p.fillRect(rect, QColor(c['panel']))
                p.setFont(self.font())
                p.drawText(rect, Qt.AlignCenter, '等待串口收发数据')
            p.end()
            return
        for column, tone in enumerate(('rx', 'tx')):
            color = QColor(c[tone])
            points = [QPointF(area.right() - step * i, area.bottom() - area.height() * v[column] / ceiling)
                      for i, v in enumerate(reversed(self.samples))]
            path = QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            fill = QPainterPath(path)
            fill.lineTo(points[-1].x(), area.bottom())
            fill.lineTo(points[0].x(), area.bottom())
            gradient = QLinearGradient(area.topLeft(), area.bottomLeft())
            gradient.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 65))
            gradient.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 6))
            p.fillPath(fill, gradient)
            p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setBrush(color)
            p.setPen(Qt.NoPen)
            p.drawEllipse(points[0], 2.7, 2.7)
        if self.hover is not None and self.hover < len(self.samples):
            rx, tx = self.samples[-1 - self.hover]
            x = area.right() - step * self.hover
            p.setPen(QColor(c['edge']))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            info = f'{self.hover} 秒前    RX {format_bytes(rx)}/s    TX {format_bytes(tx)}/s'
            width = p.fontMetrics().horizontalAdvance(info) + 20
            box = QRectF(max(2, min(x + 8, self.width() - width - 2)), area.top(), width, 24)
            p.setBrush(QColor(c['panel']))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor(c['text']))
            p.drawText(box, Qt.AlignCenter, info)
        p.end()


class TrafficPanel(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty('card', True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 11)
        layout.setSpacing(7)
        heading = QHBoxLayout()
        heading.addWidget(label('串口流量', heading=True), 1)
        heading.addWidget(label('最近 60 秒', muted=True))
        layout.addLayout(heading)
        readouts = QHBoxLayout()
        self.rates, self.totals = [], []
        for title, key in (('RX', 'rx'), ('TX', 'tx')):
            group = QHBoxLayout()
            group.setSpacing(7)
            group.addWidget(label(title, tone=key, pill=True))
            rate = label('0 B/s', tone=key, heading=True, mono=True)
            total = label('共 0 B', muted=True)
            self.rates.append(rate)
            self.totals.append(total)
            group.addWidget(rate)
            group.addWidget(total, 1)
            readouts.addLayout(group, 1)
        layout.addLayout(readouts)
        self.chart = TrafficChart()
        layout.addWidget(self.chart, 1)

    def sample(self, rx, tx, received, sent):
        self.chart.append(rx, tx)
        for i, (rate, total) in enumerate(((rx, received), (tx, sent))):
            self.rates[i].setText(format_bytes(rate) + '/s')
            self.totals[i].setText('共 ' + format_bytes(total))
            self.totals[i].setToolTip(f'{total:,} 字节')

    def reset(self):
        self.sample(0, 0, 0, 0)
        self.chart.reset()
