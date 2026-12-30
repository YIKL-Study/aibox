"""Paint workbench accents and in-app glyphs without modifying the application icon."""
from functools import lru_cache

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QAbstractButton, QGraphicsDropShadowEffect, QLabel, QPushButton, QTabWidget

from aibox.ui.theme import LIGHT, colors


# Glyph strokes use a 24-point viewbox. Circles are specified as (x, y, radius).
_GLYPHS = {
    'copy': ((((8, 8), (20, 8), (20, 21), (8, 21), (8, 8)),
              ((15, 5), (15, 3), (3, 3), (3, 15), (5, 15))), ()),
    'wrap': ((((3, 5), (21, 5)), ((3, 11), (17, 11), (20, 12), (21, 14),
              (20, 16), (17, 17), (12, 17)), ((15, 14), (12, 17), (15, 20)), ((3, 17), (7, 17))), ()),
    'collapse': ((((3, 5), (21, 5), (21, 19), (3, 19), (3, 5)),
                  ((9, 5), (9, 19)), ((16, 9), (13, 12), (16, 15))), ()),
    'expand': ((((3, 5), (21, 5), (21, 19), (3, 19), (3, 5)),
                ((9, 5), (9, 19)), ((13, 9), (16, 12), (13, 15))), ()),
    'dark': ((((11, 3), (8, 4), (5, 7), (4, 11), (5, 15), (8, 18), (12, 20),
               (16, 19), (19, 16), (20, 13), (16, 14), (12, 12), (10, 8), (11, 3)),), ()),
    'light': ((((12, 2), (12, 4)), ((12, 20), (12, 22)), ((2, 12), (4, 12)), ((20, 12), (22, 12)),
               ((5, 5), (6, 6)), ((18, 18), (19, 19)), ((5, 19), (6, 18)), ((18, 6), (19, 5))),
              ((12, 12, 4.5),)),
    'system': ((((3, 4), (21, 4), (21, 16), (3, 16), (3, 4)), ((12, 16), (12, 20)), ((8, 20), (16, 20))), ()),
    'right': ((((9, 6), (15, 12), (9, 18)),), ()),
    'plus': ((((5, 12), (19, 12)), ((12, 5), (12, 19))), ()),
    'rx': ((((6, 11), (12, 17), (18, 11)), ((12, 17), (12, 3)), ((4, 21), (20, 21))), ()),
    'tx': ((((6, 10), (12, 4), (18, 10)), ((12, 4), (12, 18)), ((4, 21), (20, 21))), ()),
    'alert': ((((12, 3), (22, 20), (2, 20), (12, 3)), ((12, 9), (12, 13)), ((12, 16), (12, 16.1))), ()),
    'play': ((((7, 4), (20, 12), (7, 20), (7, 4)),), ()),
    'edit': ((((4, 20), (5, 15), (16, 4), (20, 8), (9, 19), (4, 20)), ((13, 7), (17, 11))), ()),
    'simulator': ((((3, 5), (21, 5), (21, 19), (3, 19), (3, 5)),
                   ((6, 13), (9, 13), (11, 9), (14, 15), (16, 12), (18, 12))), ()),
    'clock': ((((12, 7), (12, 12), (16, 14)),), ((12, 12, 9),)),
    'home': ((
        ((3, 11), (12, 4), (21, 11)),
        ((6, 10), (6, 20), (10, 20), (10, 15), (14, 15), (14, 20), (18, 20), (18, 10)),
    ), ()),
    'chip': ((
        ((7, 7), (17, 7), (17, 17), (7, 17), (7, 7)),
        ((10, 10), (14, 10), (14, 14), (10, 14), (10, 10)),
        ((10, 4), (10, 7)), ((14, 4), (14, 7)), ((10, 17), (10, 20)), ((14, 17), (14, 20)),
        ((4, 10), (7, 10)), ((4, 14), (7, 14)), ((17, 10), (20, 10)), ((17, 14), (20, 14)),
    ), ()),
    'serial': ((
        ((4, 7), (20, 7), (18, 16), (6, 16), (4, 7)),
        ((10, 16), (10, 19), (14, 19), (14, 16)),
        ((8, 11), (8.1, 11)), ((12, 11), (12.1, 11)), ((16, 11), (16.1, 11)),
    ), ()),
    'network': ((
        ((10, 8), (6, 15)), ((14, 8), (18, 15)), ((8, 18), (16, 18)),
    ), ((12, 6, 2.5), (5, 18, 2.5), (19, 18, 2.5))),
    'tools': ((
        ((4, 4), (10, 4), (10, 10), (4, 10), (4, 4)),
        ((14, 4), (20, 4), (20, 10), (14, 10), (14, 4)),
        ((4, 14), (10, 14), (10, 20), (4, 20), (4, 14)),
        ((14, 14), (20, 14), (20, 20), (14, 20), (14, 14)),
    ), ()),
    'workflow': ((
        ((6, 6), (12, 6), (12, 18), (17, 18)), ((12, 12), (17, 12)),
    ), ((4, 6, 2), (19, 12, 2), (19, 18, 2))),
    'terminal': ((
        ((3, 5), (21, 5), (21, 19), (3, 19), (3, 5)),
        ((7, 9), (10, 12), (7, 15)), ((13, 15), (17, 15)),
    ), ()),
    'activity': ((
        ((3, 12), (7, 12), (10, 5), (14, 18), (17, 12), (21, 12)),
    ), ()),
    'settings': ((
        ((4, 6), (7, 6)), ((11, 6), (20, 6)), ((4, 12), (13, 12)), ((17, 12), (20, 12)),
        ((4, 18), (8, 18)), ((12, 18), (20, 18)),
    ), ((9, 6, 2), (15, 12, 2), (10, 18, 2))),
    'info': ((
        ((12, 11), (12, 16)), ((12, 8), (12.1, 8)),
    ), ((12, 12, 8),)),
    'search': ((
        ((15, 15), (20, 20)),
    ), ((10.5, 10.5, 5.5),)),
    'link': ((
        ((11, 8), (14, 5), (17, 5), (19, 7), (19, 10), (16, 13), (13, 13)),
        ((13, 16), (10, 19), (7, 19), (5, 17), (5, 14), (8, 11), (11, 11)),
        ((9, 15), (15, 9)),
    ), ()),
    'send': ((
        ((4, 5), (21, 12), (4, 19), (7, 12), (4, 5)), ((7, 12), (20, 12)),
    ), ()),
    'refresh': ((
        ((19, 9), (16, 5), (10, 4), (5, 7), (4, 12)),
        ((15, 9), (19, 9), (19, 5)),
        ((5, 15), (8, 19), (14, 20), (19, 17), (20, 12)),
        ((9, 15), (5, 15), (5, 19)),
    ), ()),
    'commands': ((
        ((13, 3), (6, 13), (11, 13), (10, 21), (18, 10), (13, 10), (13, 3)),
    ), ()),
    'folder': ((
        ((3, 7), (9, 7), (11, 9), (21, 9), (21, 18), (3, 18), (3, 7)),
    ), ()),
    'clear': ((
        ((5, 7), (19, 7)), ((9, 7), (9, 4), (15, 4), (15, 7)),
        ((7, 7), (8, 20), (16, 20), (17, 7)), ((11, 10), (11, 17)), ((14, 10), (14, 17)),
    ), ()),
    'file': ((
        ((6, 4), (14, 4), (18, 8), (18, 20), (6, 20), (6, 4)),
        ((14, 4), (14, 8), (18, 8)), ((9, 12), (15, 12)), ((9, 16), (15, 16)),
    ), ()),
}


@lru_cache(maxsize=96)
def ui_icon(name, foreground=LIGHT['secondary']):
    strokes, circles = _GLYPHS[name]
    icon = QIcon()
    for mode, color in ((QIcon.Mode.Normal, foreground), (QIcon.Mode.Disabled, '#74899D')):
        pixmap = QPixmap(48, 48)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for stroke in strokes:
            painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in stroke]))
        for x, y, radius in circles:
            painter.drawEllipse(QPointF(x, y), radius, radius)
        painter.end()
        icon.addPixmap(pixmap, mode)
        if mode == QIcon.Mode.Normal:
            icon.addPixmap(pixmap, QIcon.Mode.Selected)
    return icon


def set_button_icon(button, name, size=16, tone='secondary'):
    button.setProperty('glyph', name)
    button.setProperty('iconTone', tone)
    button.setIcon(ui_icon(name, colors(button)[tone]))
    button.setIconSize(QSize(size, size))


def icon_badge(name, size=27, tone='accent'):
    badge = QLabel()
    badge.setProperty('iconBadge', True)
    badge.setProperty('tone', tone)
    badge.setProperty('glyph', name)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setFixedSize(size, size)
    badge.setPixmap(ui_icon(name, LIGHT[tone]).pixmap(QSize(size - 9, size - 9)))
    return badge


def refresh_icons(root):
    palette = colors(root)
    for cls in (QAbstractButton, QAction, QLabel):
        for item in root.findChildren(cls):
            glyph = item.property('glyph')
            if not glyph:
                continue
            if isinstance(item, QLabel):
                size = item.width() - 9
                item.setPixmap(ui_icon(glyph, palette[item.property('tone')]).pixmap(QSize(size, size)))
            else:
                item.setIcon(ui_icon(glyph, palette[item.property('iconTone') or 'secondary']))


class ToolPageTabs(QTabWidget):
    """Reserve space for the current form, never for the tallest hidden tool."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(self.updateGeometry)

    def _hint(self, minimum):
        page = self.currentWidget()
        if page is None:
            return QSize(0, 0)
        hint = page.minimumSizeHint() if minimum else page.sizeHint()
        size = hint.expandedTo(page.minimumSize()) + QSize(4, 4)
        if not self.tabBar().isHidden():
            bar = self.tabBar().minimumSizeHint() if minimum else self.tabBar().sizeHint()
            size = QSize(max(bar.width(), size.width()), size.height() + bar.height())
        return size

    def minimumSizeHint(self):
        return self._hint(True)

    def sizeHint(self):
        return self._hint(False)


class ActionButton(QPushButton):
    """Accent the main action and brighten it on hover."""
    def __init__(self, label, glyph, parent=None):
        super().__init__(label, parent)
        self.setProperty('variant', 'primary')
        self.setIcon(ui_icon(glyph, '#E1F9FF'))
        self.setIconSize(QSize(17, 17))
        self._halo = QGraphicsDropShadowEffect(self)
        self._halo.setOffset(0, 2)
        self.setGraphicsEffect(self._halo)
        self._set_glow(False)

    def _set_glow(self, hovered):
        self._halo.setBlurRadius(10 if hovered else 5)
        self._halo.setColor(QColor(32, 79, 180, 110 if hovered else 50))

    def enterEvent(self, event):
        self._set_glow(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._set_glow(False)
        super().leaveEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange and hasattr(self, '_halo'):
            self._halo.setEnabled(self.isEnabled())
        super().changeEvent(event)
