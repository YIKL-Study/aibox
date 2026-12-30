"""Small, composable work areas for native PySide tool pages."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QFormLayout, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QSizePolicy, QSplitter, QVBoxLayout,
)

from aibox.ui.dashboard import label
from aibox.ui.data_highlight import DataHighlighter, DirectionTotals
from aibox.ui.theme import set_tone
from aibox.ui.workbench_visuals import icon_badge, set_button_icon


def hint(text):
    item = label(text, muted=True)
    item.setWordWrap(True)
    return item


def primary(button, glyph=None):
    button.setProperty('variant', 'primary')
    if glyph:
        set_button_icon(button, glyph, tone='onPrimary')
    return button


def form():
    fields = QFormLayout()
    fields.setContentsMargins(0, 0, 0, 0)
    fields.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    fields.setHorizontalSpacing(10)
    fields.setVerticalSpacing(5)
    fields.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    return fields


def row(*widgets):
    line = QHBoxLayout()
    line.setSpacing(6)
    for widget in widgets:
        if widget is None:
            line.addStretch()
        else:
            line.addWidget(widget)
    return line


def split(first, second, weights=(1, 1)):
    """Resizable side-by-side work areas. Keep both sets of controls reachable."""
    panes = QSplitter(Qt.Horizontal)
    panes.setChildrenCollapsible(False)
    panes.setHandleWidth(8)
    for widget in (first, second):
        widget.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        panes.addWidget(widget)
    panes.setSizes([n * 400 for n in weights])
    return panes


class Badge(QLabel):
    """Short status or measurement. Always pair the color with a readable value."""
    def __init__(self, text, tone='muted'):
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        self.setProperty('pill', True)
        self.setProperty('tone', tone)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def show_value(self, text, tone):
        self.setText(text)
        set_tone(self, tone)

    def show_result(self, result, error=''):
        """Use explicit device/task state. Returning data alone is not a pass."""
        data = result if isinstance(result, dict) else {}
        states = {
            'passed': ('通过', 'ok'), 'failed': ('失败', 'error'),
            'cancelled': ('已取消', 'warn'), 'timeout': ('超时', 'warn'),
            'running': ('运行中', 'accent'), 'error': ('错误', 'error'),
        }
        status = str(data.get('status', '')).lower()
        if error:
            if '取消' in str(error):
                self.show_value('已取消', 'warn')
            else:
                self.show_value('失败', 'error')
        elif status in states:
            self.show_value(*states[status])
        elif isinstance(data.get('ok'), bool):
            self.show_value('已完成' if data['ok'] else '失败', 'ok' if data['ok'] else 'error')
        elif isinstance(data.get('valid'), bool):
            self.show_value('校验通过' if data['valid'] else '校验失败', 'ok' if data['valid'] else 'error')
        elif 'available' in data:
            self.show_value(*(('工具可用', 'ok') if data['available'] else ('工具缺失', 'warn')))
        elif 'connected' in data:
            self.show_value(*(('已连接', 'ok') if data['connected'] else ('未连接', 'muted')))
        elif 'exit_code' in data and isinstance(data['exit_code'], int):
            self.show_value(f"退出码 {data['exit_code']}", 'ok' if data['exit_code'] == 0 else 'error')
        else:
            self.show_value('已返回', 'accent')


class ByteTotals(DirectionTotals):
    """Compact RX and TX values, with exact counts accessible even for long sessions."""
    def __init__(self):
        super().__init__()
        self.setProperty('telemetry', True)
        self._values = None
        self.update_counts(0, 0)

    @staticmethod
    def _size(value):
        if value < 1024:
            return f'{value} B'
        for unit in ('KiB', 'MiB', 'GiB', 'TiB'):
            value /= 1024
            if value < 1024:
                break
        return f'{value:.1f} {unit}'

    def update_counts(self, rx, tx):
        if self._values == (rx, tx):
            return
        self._values = (rx, tx)
        self.setText(f'RX {self._size(rx)}  TX {self._size(tx)}')
        detail = f'RX {rx:,} 字节  TX {tx:,} 字节'
        self.setAccessibleName(detail)
        self.setToolTip(detail)


class Section(QFrame):
    def __init__(self, title, glyph, tone='accent', *extras):
        super().__init__()
        self.setProperty('card', True)
        self.setAccessibleName(title)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(11, 9, 11, 10)
        self.body.setSpacing(7)
        self.title = label(title, panelTitle=True)
        self.head = row(icon_badge(glyph, 24, tone), self.title, None, *extras)
        self.body.addLayout(self.head)


def highlight(editor, placeholder=''):
    """Use layout formatting only. Keep text, selections, and undo history intact."""
    if placeholder:
        editor.setPlaceholderText(placeholder)
    if not hasattr(editor, 'highlighter'):
        editor.highlighter = DataHighlighter(editor, json=True)
    return editor


class OutputPanel(Section):
    """Read-only data with local wrap/copy controls operating on the exact display."""
    def __init__(self, title, editor, placeholder, *, glyph='activity', tone='rx'):
        super().__init__(title, glyph, tone)
        self.editor = highlight(editor, placeholder)
        editor.setAccessibleName(title)
        editor.setReadOnly(True)
        self.wrap = self._control('wrap', '自动换行')
        self.wrap.setCheckable(True)
        self.wrap.setChecked(editor.lineWrapMode() != QPlainTextEdit.NoWrap)
        self.wrap.toggled.connect(self._set_wrap)
        self.copy = self._control('copy', '复制显示内容')
        self.copy.clicked.connect(self._copy)
        self.body.addWidget(editor, 1)

    def _control(self, glyph, name):
        button = QPushButton()
        button.setAccessibleName(name)
        button.setToolTip(name)
        button.setProperty('compactAction', True)
        set_button_icon(button, glyph, 15)
        self.head.addWidget(button)
        return button

    def _set_wrap(self, enabled):
        mode = QPlainTextEdit.WidgetWidth if enabled else QPlainTextEdit.NoWrap
        self.editor.setLineWrapMode(mode)

    def _copy(self):
        if not self.editor.document().isEmpty():
            QApplication.clipboard().setText(self.editor.toPlainText())
