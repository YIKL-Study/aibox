"""Watch table for the current GDB stop. Only explicit user actions write values."""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem,
)

from aibox.core.gdb_bridge import WATCH_LIMIT, watch_expression, watch_literal
from aibox.core.watch_values import integer_value, watch_scalar
from aibox.ui.panels import Badge, Section, hint, primary, row
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE


class WatchPanel(Section):
    requested = Signal(str, dict)
    updated = Signal()

    def __init__(self, status, session):
        super().__init__('变量监视', 'activity', 'violet')
        self.status = status
        self.session = session
        self.info = {}
        self.busy = False
        self.read_stop = None
        self.attempted_stop = None
        self.state = Badge('未连接')
        self.head.addWidget(self.state)
        self.expression = QLineEdit()
        self.expression.setAccessibleName('Watch 变量名')
        self.expression.setMaxLength(256)
        self.expression.setPlaceholderText('counter、state.speed、buf[3]')
        self.add_button = primary(QPushButton('添加'), 'plus')
        self.refresh_button = QPushButton('刷新')
        self.remove_button = QPushButton('移除')
        self.body.addLayout(row(self.expression, self.add_button, self.refresh_button, self.remove_button))
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName('Watch 变量表')
        self.table.setHorizontalHeaderLabels(['变量', '当前值', '类型', '状态'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(28)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        header.resizeSection(3, 88)
        self.table.setItemDelegate(DataCellDelegate(self.table, badges=(3,), mono=(0, 1, 2),
                                                   columns={0: 'accent', 1: 'rx', 2: 'violet'}))
        self.body.addWidget(self.table, 1)
        self.feedback = hint('')
        self.feedback.setTextFormat(Qt.PlainText)
        self.feedback.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.body.addWidget(self.feedback)
        footer = QHBoxLayout()
        self.quick_buttons = {}
        for action, text in (('0', '写 0'), ('1', '写 1'), ('toggle', '取反')):
            button = QPushButton(text)
            button.setAutoDefault(False)
            button.setToolTip('立即将所选变量在 0 和 1 之间切换' if action == 'toggle'
                              else f'立即向所选整数或布尔变量写入 {action}')
            button.clicked.connect(lambda checked=False, key=action: self.quick_write(key))
            self.quick_buttons[action] = button
            footer.addWidget(button)
        footer.addStretch()
        self.write_button = primary(QPushButton('设置值…'), 'edit')
        footer.addWidget(self.write_button)
        self.body.addLayout(footer)
        self.add_button.clicked.connect(self.add_expression)
        self.expression.returnPressed.connect(self.add_expression)
        self.expression.textChanged.connect(self._controls)
        self.remove_button.clicked.connect(self.remove_expression)
        self.refresh_button.clicked.connect(self.refresh)
        self.write_button.clicked.connect(self.edit_value)
        self.table.currentCellChanged.connect(self._controls)
        self.table.cellDoubleClicked.connect(self._double_click)
        self.timer = QTimer(self, interval=400)
        self.timer.timeout.connect(self._poll)
        self._controls()

    def expressions(self):
        return [self.table.item(index, 0).text() for index in range(self.table.rowCount())]

    def restore(self, expressions):
        self.table.setRowCount(0)
        self.expression.clear()
        seen = set()
        if isinstance(expressions, list):
            for expression in expressions[:WATCH_LIMIT]:
                try:
                    name = watch_expression(expression)
                except ValueError:
                    continue
                if name not in seen:
                    seen.add(name)
                    self._append(name)
        self.reset_values()

    def _append(self, expression):
        index = self.table.rowCount()
        self.table.insertRow(index)
        self._cell(index, 0, expression)
        self._row(index)
        return index

    def add_expression(self):
        if self.busy:
            return
        try:
            name = watch_expression(self.expression.text())
            expressions = self.expressions()
            if name in expressions:
                index = expressions.index(name)
            elif len(expressions) >= WATCH_LIMIT:
                raise ValueError(f'最多可监视 {WATCH_LIMIT} 个变量')
            else:
                index = self._append(name)
                self.attempted_stop = None
            self.table.selectRow(index)
            self.expression.clear()
            self.feedback.setText('')
            self._poll()
        except ValueError as exc:
            self.feedback.setText(str(exc))

    def remove_expression(self):
        index = self.table.currentRow()
        if not self.busy and index >= 0:
            self.table.removeRow(index)
            self.feedback.clear()
            self._controls()

    def _cell(self, index, column, text, tone=None, tooltip=None):
        item = QTableWidgetItem(text)
        item.setToolTip(tooltip or text)
        if tone:
            item.setData(TONE_ROLE, tone)
        self.table.setItem(index, column, item)

    def _row(self, index, value='—', kind='—', state='待读取', tone='muted', detail=None):
        self._cell(index, 1, value)
        self._cell(index, 2, kind)
        self._cell(index, 3, state, tone, detail)

    def reset_values(self):
        self.read_stop = self.attempted_stop = None
        for index in range(self.table.rowCount()):
            self._row(index)
        self.feedback.clear()
        self._controls()

    def sync(self, info, busy):
        stop_id = info.get('stop_id')
        target = info.get('target_state')
        if not info.get('connected'):
            state = ('未连接', 'muted')
        elif info.get('elf_source_changed'):
            state = ('ELF 已变化', 'warn')
        elif target == 'stopped':
            state = ('已暂停', 'ok') if stop_id else ('请稍候', 'muted')
        elif target == 'running':
            state = ('运行中', 'accent')
        elif target == 'exited':
            state = ('目标已退出', 'warn')
        else:
            state = ('等待暂停', 'muted')
        self.info, self.busy = info, busy
        if not self._can_read() or (self.read_stop is not None and self.read_stop != stop_id):
            if self.read_stop is not None:
                self.reset_values()
        if self.state.text() != state[0]:
            self.state.show_value(*state)
        if not self.feedback.text() and not self._can_read():
            self.feedback.setText('暂停目标后可读取和设置变量。')
        self._controls()
        self.updated.emit()

    def _can_read(self):
        return (self.info.get('connected') and self.info.get('target_state') == 'stopped'
                and self.info.get('stop_id') and not self.info.get('elf_source_changed'))

    def _can_write(self):
        index = self.table.currentRow()
        state = self.table.item(index, 3) if index >= 0 else None
        return (not self.busy and self._can_read() and self.read_stop == self.info['stop_id']
                and state is not None and state.text() in ('已读取', '已回读', '值有差异'))

    def _controls(self):
        self.add_button.setEnabled(not self.busy and bool(self.expression.text().strip()))
        self.expression.setEnabled(not self.busy)
        self.remove_button.setEnabled(not self.busy and self.table.currentRow() >= 0)
        self.refresh_button.setEnabled(not self.busy and bool(self._can_read() and self.table.rowCount()))
        writable = bool(self._can_write())
        self.write_button.setEnabled(writable)
        index = self.table.currentRow()
        scalar = watch_scalar(self.table.item(index, 2).text()) if writable else None
        integer = scalar is not None and scalar.kind != 'float'
        for action, button in self.quick_buttons.items():
            button.setEnabled(integer and (action != 'toggle' or integer_value(self.table.item(index, 1).text()) in (0, 1)))

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _poll(self):
        self.sync(self.status(), self.busy)
        if self.isVisible() and self._can_read() and self.attempted_stop != self.info['stop_id']:
            self.refresh()

    def refresh(self):
        self.sync(self.status(), self.busy)
        if self.busy or not self._can_read() or not self.table.rowCount():
            return
        self.read_stop = None
        for index in range(self.table.rowCount()):
            self._row(index)
        self.attempted_stop = self.info['stop_id']
        self.feedback.setText('正在读取变量…')
        self.requested.emit('watch_read', dict(expressions=self.expressions()))

    def _double_click(self, index, column):
        if column == 1:
            self.edit_value()

    def quick_write(self, action):
        self.sync(self.status(), self.busy)
        if not self._can_write() or not self.quick_buttons[action].isEnabled():
            return
        index = self.table.currentRow()
        expression, current = [self.table.item(index, column).text() for column in (0, 1)]
        value = str(1 - integer_value(current)) if action == 'toggle' else action
        self._write(expression, value, current, self.read_stop)

    def _write(self, expression, value, current, stop_id):
        self.feedback.setText(f'正在写入 {expression}…')
        self.requested.emit('watch_write', dict(expression=expression, value=value,
                                                expected_value=current, stop_id=stop_id))

    def edit_value(self):
        self.sync(self.status(), self.busy)
        if not self._can_write():
            return
        index = self.table.currentRow()
        expression, current, kind = [self.table.item(index, column).text() for column in range(3)]
        stop_id = self.read_stop
        session = self.session()
        dialog = QInputDialog(self)
        dialog.setWindowTitle('设置 Watch 变量')
        prompt = f'{expression} ({kind})\n当前值 {current}\n输入十进制、0x 十六进制、0b 二进制、浮点数或 true / false。'
        dialog.setLabelText(prompt)
        for label in dialog.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
        dialog.setOkButtonText('写入目标')
        dialog.setCancelButtonText('取消')
        try:
            integer = integer_value(current)
            dialog.setTextValue(str(integer) if integer is not None else watch_literal(current))
        except ValueError:
            pass
        accepted = dialog.exec()
        text = dialog.textValue()
        dialog.deleteLater()
        if not accepted:
            return
        try:
            value = watch_literal(text)
            self.sync(self.status(), self.busy)
            if self.busy or self.session() is not session or not self._can_read() or stop_id != self.info['stop_id']:
                raise ValueError('暂停位置已变化，请刷新变量后重新设置')
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self._write(expression, value, current, stop_id)

    def finished(self, operation, result, error):
        if error:
            if operation == 'watch_write':
                stop_id = self.attempted_stop
                self.reset_values()
                self.attempted_stop = stop_id
            self.feedback.setText(error)
            return
        status = result['status']
        items = result['variables'] if operation == 'watch_read' else [result]
        positions = {name: index for index, name in enumerate(self.expressions())}
        self.read_stop = status['stop_id']
        for item in items:
            index = positions[item['expression']]
            if 'error' in item:
                self._row(index, kind=item.get('type', '—'), state='不可用', tone='error', detail=item['error'])
            elif operation == 'watch_read':
                state = ('已读取', 'ok') if item['writable'] else ('只读', 'muted')
                self._row(index, item['value'], item['type'], *state)
            else:
                confirmed = item['confirmed']
                self._row(index, item['value'], item['type'], '已回读' if confirmed else '值有差异',
                          'ok' if confirmed else 'warn')
        if operation == 'watch_read':
            errors = sum('error' in item for item in items)
            self.feedback.setText(f'有 {errors} 项不可读取，悬停状态查看原因。' if errors else '')
        else:
            self.feedback.setText(f"{result['expression']} 已写入并回读。" if result['confirmed']
                                  else '写入结果或回读值与输入不一致，请核对目标变量。')
