"""Paint semantic cells while keeping table text available for accessibility and copy."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from aibox.ui.theme import colors

TONE_ROLE = int(Qt.UserRole) + 21
TIMING_ROLE = TONE_ROLE + 1
STATE_TONES = {
    'passed': 'ok', 'failed': 'error', 'cancelled': 'warn', 'interrupted': 'error',
    'cancelling': 'warn', 'running': 'accent', 'step_start': 'accent',
}


class DataCellDelegate(QStyledItemDelegate):
    """Draw timing marks and compact status labels without a widget per cell."""
    def __init__(self, view, *, badges=(), mono=(), columns=None):
        super().__init__(view)
        self.badges = badges
        self.mono = mono
        self.columns = columns or {}

    def _font(self, base, column):
        font = QFont(base)
        if column in self.mono:
            font.setFamilies(['Consolas', 'DejaVu Sans Mono', 'monospace'])
            font.setPointSizeF(max(10, font.pointSizeF()))
        if column in self.badges:
            font.setWeight(QFont.DemiBold)
        return font

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        column = index.column()
        if column in self.columns or index.data(TONE_ROLE):
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            metrics = QFontMetrics(self._font(opt.font, column))
            padding = 44 if column in self.badges else 18
            hint.setWidth(max(hint.width(), metrics.horizontalAdvance(opt.text) + padding))
            hint.setHeight(max(24, hint.height(), metrics.height() + 8))
        return hint

    def paint(self, painter, option, index):
        tone = index.data(TONE_ROLE) or self.columns.get(index.column())
        if callable(tone):
            tone = tone(index.data())
        if not tone:
            super().paint(painter, option, index)
            return
        c = colors(option.widget)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ''
        option.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, option.widget)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(opt.rect).adjusted(8, 0, -8, 0)
        painter.setClipRect(opt.rect)
        color = QColor(c[tone])
        painter.setPen(color)
        painter.setFont(self._font(opt.font, index.column()))
        timing = index.data(TIMING_ROLE)
        if index.column() in self.badges:
            self._badge(painter, rect, c, text, tone)
        elif timing is not None:
            self._timeline(painter, rect, c, text, tone, timing)
        else:
            shown = painter.fontMetrics().elidedText(text, Qt.ElideRight, int(rect.width()))
            painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, shown)
        painter.restore()

    @staticmethod
    def _badge(p, rect, c, text, tone):
        text_width = p.fontMetrics().horizontalAdvance(text)
        marker = rect.width() >= text_width + 22
        width = min(rect.width(), text_width + (26 if marker else 10))
        height = min(rect.height() - 4, p.fontMetrics().height() + 6)
        box = QRectF(0, 0, width, height)
        box.moveCenter(rect.center())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c.get(tone + 'Soft', c['subtle'])))
        p.drawRoundedRect(box, 6, 6)
        if marker:
            p.setBrush(QColor(c[tone]))
            p.drawEllipse(QPointF(box.left() + 10, box.center().y()), 2.7, 2.7)
        p.setPen(QColor(c[tone]))
        label = box.adjusted(17 if marker else 5, 0, -5, 0)
        shown = p.fontMetrics().elidedText(text, Qt.ElideRight, max(0, int(label.width())))
        p.drawText(label, Qt.AlignVCenter | Qt.AlignLeft, shown)

    @staticmethod
    def _timeline(p, rect, c, text, tone, timing):
        end, maximum, marks = timing
        width = p.fontMetrics().horizontalAdvance(text)
        y = rect.center().y()
        left, right = rect.left() + 2, rect.right() - max(86, width) - 11
        if right - left > 28:
            p.setPen(QPen(QColor(c['edge']), 2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(left, y), QPointF(right, y))
            if end is not None:
                unit = (right - left) / max(1, maximum)
                stop = left + unit * end
                color = QColor(c[tone])
                p.setPen(QPen(color, 3, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(left, y), QPointF(stop, y))
                p.setPen(QPen(QColor(c['panel']), 1))
                p.setBrush(color)
                # Several packets may land on the same pixel in a recorded stream.
                for offset in {round(unit * ms) for ms in marks}:
                    p.drawEllipse(QPointF(left + offset, y), 3.8, 3.8)
                if tone == 'error':
                    p.setPen(QPen(color, 2))
                    p.drawLine(QPointF(stop, y - 5), QPointF(stop, y + 5))
        p.setPen(QColor(c['secondary']))
        p.drawText(rect, Qt.AlignVCenter | Qt.AlignRight, text)
