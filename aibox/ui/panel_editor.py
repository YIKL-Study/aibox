"""Edit individual controls without executing or evaluating user input."""
from copy import deepcopy
import json

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QPushButton, QVBoxLayout, QWidget,
)

from aibox.core.device_panel import Panel
from aibox.ui.dashboard import label
from aibox.ui.panels import row, primary


class PanelEditor(QDialog):
    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.setWindowTitle('配置设备面板')
        self.resize(740, 560)
        self.items = deepcopy(config.get('widgets', []))
        outer = QVBoxLayout(self)
        self.title = QLineEdit(config.get('title', '设备控制面板'))
        outer.addLayout(row(QLabel('面板名称'), self.title))
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        left = QVBoxLayout()
        body.addLayout(left, 2)
        self.listing = QListWidget()
        left.addWidget(self.listing)
        self.new_control = QPushButton('新增控件')
        self.delete_control = QPushButton('删除')
        left.addLayout(row(self.new_control, self.delete_control))
        right = QWidget()
        body.addWidget(right, 3)
        self.form = QFormLayout(right)
        self.kind = QComboBox()
        for key, text in [('value', '数值显示'), ('indicator', '指示灯'), ('gauge', '仪表盘'),
                          ('plot', '趋势曲线'), ('button', '按钮'), ('slider', '滑块'), ('number', '数值输入')]:
            self.kind.addItem(text, key)
        self.hex = QCheckBox('按 HEX 发送')
        self.ending = QComboBox()
        for mode in ('none', 'crlf', 'lf', 'cr'):
            self.ending.addItem('不追加' if mode == 'none' else mode.upper(), mode)
        self.form.addRow('控件类型', self.kind)
        for field, caption, hint in [
                ('key', '唯一 ID', '如 speed'), ('name', '显示名称', '如目标转速'),
                ('field', '接收字段', '如 rpm'), ('unit', '单位', '可选，如 RPM'),
                ('low', '最小值', '0'), ('high', '最大值', '100'),
                ('default', '初始值', '留空使用最小值'), ('digits', '小数位数', '0–6'),
                ('on', '点亮值', '默认 1'), ('payload', '发送内容', '文本或十六进制字节')]:
            widget = QLineEdit()
            widget.setPlaceholderText(hint)
            setattr(self, field, widget)
            self.form.addRow(caption, widget)
        self.form.addRow('格式', self.hex)
        self.form.addRow('追加行尾', self.ending)
        self.save_control = QPushButton('保存当前控件')
        self.form.addRow(self.save_control)
        self.feedback = label('先保存当前控件，再切换其他控件。应用后主串口保持只读。', muted=True)
        self.feedback.setWordWrap(True)
        outer.addWidget(self.feedback)
        self.apply_button = primary(QPushButton('应用面板'))
        cancel = QPushButton('取消')
        outer.addLayout(row(None, cancel, self.apply_button))
        self.listing.currentRowChanged.connect(self._select)
        self.new_control.clicked.connect(self._new)
        self.delete_control.clicked.connect(self._delete)
        self.kind.currentIndexChanged.connect(self._visible)
        self.hex.toggled.connect(self._visible)
        self.save_control.clicked.connect(self._save)
        self.apply_button.clicked.connect(self._apply)
        cancel.clicked.connect(self.reject)
        self._refresh(0 if self.items else -1)

    def _visible(self):
        kind = self.kind.currentData()
        setting = kind in ('number', 'slider')
        for control, visible in (
                (self.field, not setting and kind != 'button'),
                (self.unit, kind not in ('button', 'indicator')),
                (self.low, setting or kind == 'gauge'), (self.high, setting or kind == 'gauge'),
                (self.default, setting), (self.digits, kind == 'number'), (self.on, kind == 'indicator'),
                (self.hex, kind == 'button'), (self.payload, setting or kind == 'button'),
                (self.ending, setting or (kind == 'button' and not self.hex.isChecked()))):
            self.form.setRowVisible(control, visible)
        self.payload.setPlaceholderText('如 SPEED {value}' if setting else '文本或十六进制字节')

    def _refresh(self, index):
        with QSignalBlocker(self.listing):
            self.listing.clear()
            for item in self.items:
                self.listing.addItem(f"{item['label']}  ·  {item['id']}")
            self.listing.setCurrentRow(index)
        self._select(index)

    def _new(self):
        self.listing.setCurrentRow(-1)
        self._select(-1)

    def _select(self, index):
        item = self.items[index] if index >= 0 else {}
        self.kind.setCurrentIndex(self.kind.findData(item.get('type', 'value')))
        self.key.setText(item.get('id', ''))
        self.name.setText(item.get('label', ''))
        self.low.setText(str(item.get('min', 0)))
        self.high.setText(str(item.get('max', 100)))
        self.digits.setText(str(item.get('decimals', 0)))
        for key in ('field', 'unit', 'default', 'on'):
            getattr(self, key).setText(str(item.get(key, '')))
        self.payload.setText(item.get('hex', item.get('text', '')))
        self.hex.setChecked('hex' in item)
        self.ending.setCurrentIndex(self.ending.findData(item.get('ending', 'none')))
        self.delete_control.setEnabled(index >= 0)
        self._visible()

    def _delete(self):
        index = self.listing.currentRow()
        if index >= 0:
            self.items.pop(index)
            self._refresh(min(index, len(self.items) - 1))

    def _value(self):
        kind = self.kind.currentData()
        item = dict(type=kind, id=self.key.text().strip(), label=self.name.text().strip())
        if kind in ('value', 'plot', 'indicator', 'gauge'):
            item['field'] = self.field.text().strip()
        if kind not in ('indicator', 'button') and self.unit.text().strip():
            item['unit'] = self.unit.text().strip()
        if kind in ('gauge', 'number', 'slider'):
            item.update(min=json.loads(self.low.text()), max=json.loads(self.high.text()))
        if kind == 'indicator' and self.on.text().strip():
            item['on'] = json.loads(self.on.text())
        if kind == 'number':
            item['decimals'] = int(self.digits.text())
        if kind in ('slider', 'number') and self.default.text().strip():
            item['default'] = json.loads(self.default.text())
        if kind == 'button' and self.hex.isChecked():
            item['hex'] = self.payload.text()
        elif kind in ('slider', 'number', 'button'):
            item.update(text=self.payload.text(), ending=self.ending.currentData())
        return item

    def _save(self):
        items = list(self.items)
        index = self.listing.currentRow()
        try:
            if index < 0:
                index = len(items)
                items.append(self._value())
            else:
                items[index] = self._value()
            Panel(dict(version=1, title=self.title.text().strip(), widgets=items))
        except (ValueError, RecursionError) as exc:
            self.feedback.setText('请检查配置 ' + str(exc))
            return False
        self.items = items
        self._refresh(index)
        self.feedback.setText('控件已保存，点「应用面板」使更改生效。')
        return True

    def panel(self):
        return Panel(dict(version=1, title=self.title.text().strip(), widgets=self.items))

    def _apply(self):
        if (self.listing.currentRow() >= 0 or self.key.text() or self.name.text()) and not self._save():
            return
        try:
            self.panel()
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self.accept()
