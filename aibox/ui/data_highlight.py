"""Display-only highlighting. Never add annotations to the received text."""
from functools import lru_cache
import re

from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import (
    QColor, QFont, QPainter, QSyntaxHighlighter, QTextCharFormat, QTextFormat,
)
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QWidget

from aibox.ui.presentation import log_foreground
from aibox.ui.theme import colors, DARK, LIGHT


_SOURCE_COLOR = int(QTextFormat.UserProperty)
_DIRECTION = _SOURCE_COLOR + 1
# Bounded token lengths keep malformed payloads and unfinished records cheap to display.
_TOKENS = re.compile(
    r'(?P<muted>^\s*(?:\d{1,9}\. )?(?:\[\d\d:\d\d:\d\d\.\d{3}\] )|^\d{1,9}\. )'
    r'|(?P<error>\b(?:FAIL(?:ED)?|FAULT|FATAL|PANIC|ERR)\b|失败|断开|断线)'
    r'|(?P<warn>\b(?:WARN(?:ING)?|TIMEOUT)\b|警告|超时|取消)'
    r'|(?P<ok>\b(?:PASS(?:ED)?|SUCCESS|READY|TRUE)\b|通过|已就绪|收到回包)'
    r'|(?P<rx>\b[^\W\d][\w.\-]{0,47}(?=["\x27]?\s{0,8}[:=]))'
    r'|(?P<violet>(?<![\w.])(?:0x[0-9a-f]+|[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[-+]?\d+)?))'
    r'|(?P<accent>(?<![A-Za-z])(?:°[CF]|m?[AVW]|[kMG]?Hz|r?pm|ms|us|µs|[kmg]?B/s|dBm|%)(?![A-Za-z]))',
    re.IGNORECASE,
)
_HEX_RUN = re.compile(r'(?<!\w)[0-9a-f]{2}(?: [0-9a-f]{2}){3,511}(?!\w)', re.IGNORECASE)
_DIRECTION_PREFIX = re.compile(r'^(\s*\d+\.\d{3}\s+|\[\d\d:\d\d:\d\d\.\d{3}\] \[)?(RX|TX)(?:  |\] )')

# In structured responses, field names such as "error" are keys, not errors.
# Status words are deliberately distinct from booleans (e.g. "failed": false).
_STRUCTURED = re.compile(
    r'(?P<rx>"[^"\\\r\n]{1,80}"(?=\s{0,8}:)|\b[a-z_][\w.-]{0,47}(?=\s{0,4}=)|\bRX\b)'
    r'|(?P<tx>\bTX\b)'
    r'|(?P<error>\b(?:errors?|err|fail(?:ed|ure)?|fault|panic|fatal|denied|offline|disconnected)\b'
    r'|失败|错误|异常|已断开|未通过|不通过|不可用)'
    r'|(?P<warn>\b(?:warning|warn|timeout|cancelled|skipped|pending)\b|警告|超时|取消|跳过|未连接|未就绪)'
    r'|(?P<ok>\b(?:ok|success(?:ful)?|pass(?:ed)?|ready|connected|online|done)\b|成功|通过|已就绪|已连接|已完成)'
    r'|(?P<muted>\b(?:null|none)\b|\[\d\d:\d\d:\d\d(?:\.\d{1,6})?\])'
    r'|(?P<accent>\b(?:true|false)\b|(?<![a-z])(?:°[CF]|[mun]?[AVW]|[kMG]?Hz|rpm|[munµ]?s|[kmgt]?i?B(?:/s)?|dBm|%)(?![a-z]))'
    r'|(?P<violet>(?<![a-z0-9_.])(?:0x[0-9a-f]+|0b[01]+|[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[-+]?\d+)?))',
    re.IGNORECASE,
)


@lru_cache(maxsize=256)
def line_format(source, direction, dark):
    """Preserve the exact source for alerts when changing theme without replaying data."""
    fmt = QTextCharFormat()
    if source:
        fmt.setProperty(_SOURCE_COLOR, source)
        fmt.setForeground(log_foreground(source, dark))
    if direction != 'RX':
        fmt.setProperty(_DIRECTION, direction)
    return fmt


def _metadata(block):
    fragment = block.begin().fragment()
    if not fragment.isValid():
        return 'RX', None
    fmt = fragment.charFormat()
    return fmt.property(_DIRECTION) or 'RX', fmt.property(_SOURCE_COLOR)


class DataHighlighter(QSyntaxHighlighter):
    """Qt layout ranges preserve raw selections, undo history, timestamps and disk logs."""
    def __init__(self, editor, *, uart=False, json=False):
        super().__init__(editor.document())
        self.uart = uart
        self.json = json
        self.enabled = True
        self.hex_mode = False
        self._editor = editor
        self._generation = 0
        self._lazy = False
        self._refresh = QTimer(self, singleShot=True, interval=0)
        self._refresh.timeout.connect(self._refresh_visible)
        editor.updateRequest.connect(self._schedule_refresh)
        editor.installEventFilter(self)
        self.update_colors(LIGHT, refresh=False)

    def update_colors(self, palette, refresh=True):
        self.dark = palette is DARK
        self.formats = {key: QColor(palette[key]) for key in
                        ('muted', 'accent', 'rx', 'tx', 'violet', 'warn', 'error', 'ok')}
        if refresh:
            self._recolor()

    def set_enabled(self, enabled):
        if self.enabled != enabled:
            self.enabled = enabled
            self._recolor()

    def _recolor(self):
        self._generation += 1
        self._lazy = self.document().blockCount() > 256
        # Some editors invalidate a calculation or reload a task on textChanged.
        # Formatting a document must not masquerade as a user edit.
        with QSignalBlocker(self._editor):
            if self._lazy:
                self._refresh_visible()
            else:
                self.rehighlight()

    def _schedule_refresh(self, *_):
        # Do not re-enter the document while Qt is laying out a receive batch.
        if self._lazy and not self._refresh.isActive():
            self._refresh.start()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Show:
            self._schedule_refresh()
        return super().eventFilter(obj, event)

    def _refresh_visible(self):
        if not self._lazy or not self._editor.isVisible():
            return
        block = self._editor.firstVisibleBlock()
        last = self._editor.cursorForPosition(self._editor.viewport().rect().bottomRight()).blockNumber()
        while block.isValid() and block.blockNumber() <= last + 1:
            if block.userState() != self._generation:
                with QSignalBlocker(self._editor):
                    self.rehighlightBlock(block)
                # Stamp after rehighlightBlock. Changing syntax state inside
                # highlightBlock would propagate to every following block.
                block.setUserState(self._generation)
            block = block.next()

    def highlightBlock(self, text):
        if not text:
            return
        if self.uart:
            _, source = _metadata(self.currentBlock())
            if source:
                # Alert rules, AT results, parsed frames and sent lines have priority.
                self.setFormat(0, self.currentBlock().length() - 1, log_foreground(source, self.dark))
                return
            if not self.enabled:
                return
            if self.hex_mode:
                # Alternate groups of four bytes. Never loop over an unbounded packet.
                head = re.match(r'^(?:\d+\. )?(?:\[\d\d:\d\d:\d\d\.\d{3}\] )?', text).end()
                self.setFormat(0, head, self.formats['muted'])
                for i in range(head, min(len(text), head + 1536), 12):
                    key = 'rx' if (i - head) % 24 == 0 else 'violet'
                    self.setFormat(i, min(11, len(text) - i), self.formats[key])
                return
        elif not self.json:
            prefix = _DIRECTION_PREFIX.match(text)
            if prefix:
                self.setFormat(0, prefix.start(2), self.formats['muted'])
                self.setFormat(prefix.start(2), self.currentBlock().length() - 1,
                               self.formats[prefix[2].lower()])
                return
        if self.json:
            # Native firmware preview: eight address digits, 16 bytes, ASCII.
            if re.match(r'^[0-9A-Fa-f]{8}  [0-9A-Fa-f]{2} ', text):
                self.setFormat(0, 8, self.formats['accent'])
                for i in range(4):
                    self.setFormat(10 + 12 * i, 11, self.formats['rx' if i % 2 == 0 else 'violet'])
                return
            text = text[:2048]
        elif len(text) > 2048:
            return
        # Qt expects UTF-16 positions. Python indexes code points, including emoji.
        wide = not text.isascii() and len(text.encode('utf-16-le', 'surrogatepass')) != 2 * len(text)
        offset = previous = 0
        pattern = _STRUCTURED if self.json else _TOKENS
        for n, token in enumerate(pattern.finditer(text)):
            if n == 96:
                break
            if wide:
                offset += sum(ord(ch) > 0xffff for ch in text[previous:token.start()])
                previous = token.start()
            length = len(token[0]) + (sum(ord(ch) > 0xffff for ch in token[0]) if wide else 0)
            self.setFormat(token.start() + offset, length, self.formats[token.lastgroup])
        if self.json and ' ' in text:
            # Space-separated bytes in device replies and JSON, in groups of four.
            previous = offset = 0
            for run in _HEX_RUN.finditer(text):
                if wide:
                    offset += sum(ord(ch) > 0xffff for ch in text[previous:run.start()])
                    previous = run.end()
                for i in range(run.start(), run.end(), 12):
                    tone = 'rx' if (i - run.start()) % 24 == 0 else 'violet'
                    self.setFormat(i + offset, min(11, run.end() - i), self.formats[tone])


class _DirectionGutter(QWidget):
    def paintEvent(self, event):
        console = self.parentWidget()
        block = console.firstVisibleBlock()
        c = colors(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        font = QFont(console.font())
        font.setBold(True)
        font.setPixelSize(max(9, min(13, console.fontMetrics().height() - 5)))
        painter.setFont(font)
        while block.isValid():
            top = console.blockBoundingGeometry(block).translated(console.contentOffset()).top()
            if top >= self.height():
                break
            if block.isVisible() and block.length() > 1:
                direction, _ = _metadata(block)
                tone = {'RX': 'rx', 'TX': 'tx', '帧': 'ok'}[direction]
                rect = QRectF(0, top + max(0, (console.fontMetrics().height() - 15) / 2), 27, 15)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(c[tone + 'Soft']))
                painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(QColor(c[tone]))
                painter.drawText(rect, Qt.AlignCenter, direction)
            block = block.next()
        painter.end()


class SerialConsole(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.gutter = _DirectionGutter(self)
        self.gutter.setAccessibleName('RX 接收、TX 发送、帧解析')
        self.setViewportMargins(31, 0, 0, 0)
        self.updateRequest.connect(self._update_gutter)
        self.highlighter = DataHighlighter(self, uart=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_gutter()

    def _update_gutter(self, *_):
        vp = self.viewport().geometry()
        self.gutter.setGeometry(vp.x() - 31, vp.y(), 31, vp.height())
        self.gutter.update()


class DirectionTotals(QLabel):
    """Color both halves while preserving the existing accessible plain text."""
    def paintEvent(self, event):
        first, separator, second = self.text().partition('  ')
        c = colors(self)
        p = QPainter(self)
        p.setPen(QColor(c['rx']))
        p.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, first)
        p.setPen(QColor(c['tx']))
        x = self.fontMetrics().horizontalAdvance(first + separator)
        p.drawText(self.rect().adjusted(x, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, second)
        p.end()
