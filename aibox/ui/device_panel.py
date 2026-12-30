"""Declarative controls for the existing main UART. No port or worker of its own."""
import json
import math
from pathlib import Path
import sys

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QHBoxLayout,
    QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSlider,
    QVBoxLayout, QWidget,
)

from aibox.core.device_panel import Panel
from aibox.core.plot_model import PlotModel
from aibox.core.resources import write_outputs
from aibox.core.serial_monitor import SerialBuffer
from aibox.ui.dashboard import card, label
from aibox.ui.panels import Badge, primary, row
from aibox.ui.plot_widget import PlotWidget
from aibox.ui.theme import colors


def example_path():
    root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2]
    return root / 'examples/panels/motor.json'


class Gauge(QWidget):
    def __init__(self, spec):
        super().__init__()
        self.spec = spec
        self.reading = None
        self.setMinimumSize(115, 82)

    def paintEvent(self, event):
        c = colors(self)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        size = min(self.width() - 14, self.height() + 13)
        area = QRectF((self.width() - size) / 2, 6, size, size)
        p.setPen(QPen(QColor(c['line']), 8, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(area, 210 * 16, -240 * 16)
        value = self.reading
        if value is not None:
            fraction = (value - self.spec['min']) / (self.spec['max'] - self.spec['min'])
            color = c['rx'] if 0 <= fraction <= 1 else c['error']
            p.setPen(QPen(QColor(color), 8, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(area, 210 * 16, round(-240 * 16 * min(1, max(0, fraction))))
        p.setPen(self.palette().windowText().color())
        font = QFont(p.font())
        font.setBold(True)
        font.setPixelSize(17)
        p.setFont(font)
        p.drawText(area, Qt.AlignCenter, '—' if value is None else f'{value:.5g}')
        p.end()


class DevicePanel(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.model = None
        self.controls = {}
        self.actions = {}
        self._feed = self._buffer = None
        self._demo = False
        self._lost = 0
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._pump)
        layout = QVBoxLayout(self)
        self.title = label('设备控制面板', heading=True)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.example = QPushButton('电机示例')
        self.example.clicked.connect(self._example)
        self.import_button = QPushButton('导入')
        self.import_button.clicked.connect(self._import)
        self.configure = QPushButton('配置面板')
        self.configure.clicked.connect(self._configure)
        self.edit_button = QPushButton('编辑 JSON')
        self.edit_button.clicked.connect(self._edit)
        self.export_button = QPushButton('导出')
        self.export_button.clicked.connect(self._export)
        self.armed = QCheckBox('启用控制')
        self.armed.setToolTip('只允许本次主串口连接。载入配置或断线后需重新启用。')
        self.armed.toggled.connect(self._arm)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        for field in (self.example, self.import_button, self.configure, self.edit_button, self.export_button, self.armed):
            top.addWidget(field)
        layout.addLayout(top)
        self.status = label('导入 JSON 面板，或载入电机示例。配置文件不会自动发送数据。', muted=True)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        layout.addWidget(self.scroll, 1)
        self.restore({})

    def restore(self, config):
        if config:
            self.set_panel(Panel(config))
            return
        self.disconnect_feed()
        self.model = None
        self.title.setText('设备控制面板')
        self.controls.clear()
        self.actions.clear()
        self.armed.setEnabled(False)
        self.export_button.setEnabled(False)
        self.status.setText('在数据收发页连接主串口，导入面板即可观察实时数值。')
        empty, box = card()
        box.addStretch()
        intro = label('把串口数据变成专用控制面板', metric=True)
        intro.setAlignment(Qt.AlignCenter)
        box.addWidget(intro)
        hint = label('电机示例包含转速表、温度、电压、电流、目标值和操作按钮。', muted=True)
        hint.setAlignment(Qt.AlignCenter)
        box.addWidget(hint)
        try_demo = primary(QPushButton('预览电机示例'), 'activity')
        try_demo.clicked.connect(self._example)
        box.addWidget(try_demo, 0, Qt.AlignCenter)
        box.addStretch()
        self.scroll.setWidget(empty)

    def settings(self):
        return self.model.config if self.model else {}

    def load_file(self, path):
        self.set_panel(Panel.load(path))

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入设备面板', '', 'JSON (*.json)')
        if path:
            try:
                self.load_file(path)
            except (OSError, ValueError) as exc:
                self.status.setText('导入失败 ' + str(exc))

    def _example(self):
        try:
            self.load_file(example_path())
        except (OSError, ValueError) as exc:
            self.status.setText('无法载入示例 ' + str(exc))
            return
        self._demo = True
        for index in range(100):
            rpm = 1250 + round(68 * math.sin(index / 6) + 12 * math.cos(index / 2))
            self._sample({'rpm': rpm}, index / 10)
        self._display(dict(rpm=rpm, V=12.03, current=.85, temp=38.5, running=1))
        self.status.setText('示例数据 · 未发送。收到真实数据或启用控制时清除预览。请先核对协议。')

    def _configure(self):
        from aibox.ui.panel_editor import PanelEditor
        dialog = PanelEditor(self.settings(), self)
        if dialog.exec() == QDialog.Accepted:
            self.set_panel(dialog.panel())
        dialog.deleteLater()

    def _edit(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('编辑设备面板')
        dialog.resize(780, 580)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label('修改控件和指令后点应用。滑块和数值框使用 {value}，指令行尾由 ending 指定。'))
        editor = QPlainTextEdit()
        initial = self.settings() or dict(version=1, title='设备面板', widgets=[
            dict(id='rpm', type='value', label='转速', field='rpm', unit='RPM')])
        editor.setPlainText(json.dumps(initial, ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        feedback = label('', muted=True)
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        def apply():
            try:
                self.set_panel(Panel.parse(editor.toPlainText()))
            except ValueError as exc:
                feedback.setText(str(exc))
                return
            dialog.accept()
        buttons.button(QDialogButtonBox.Apply).setText('应用')
        buttons.button(QDialogButtonBox.Apply).clicked.connect(apply)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, '另存为新面板', '', 'JSON (*.json)')
        if path and self.model:
            try:
                text = json.dumps(self.model.config, ensure_ascii=False, indent=2)
                write_outputs({path: text.encode('utf8')})
                self.status.setText('已导出 ' + path)
            except (OSError, ValueError) as exc:
                self.status.setText(str(exc))

    def set_panel(self, model):
        self.disconnect_feed()
        self.model = model
        self.controls = {}
        self.actions = {}
        self._plots = {}
        self.title.setText(model.config['title'])
        self.title.setToolTip(model.config['title'])
        self.export_button.setEnabled(True)
        content = QWidget()
        stack = QVBoxLayout(content)
        stack.setContentsMargins(0, 0, 6, 0)
        for types, columns in [(('gauge', 'value', 'indicator'), 5), (('slider', 'number'), 2),
                               (('button',), 5), (('plot',), 1)]:
            specs = [w for w in model.widgets if w['type'] in types]
            for i in range(0, len(specs), columns):
                line = QHBoxLayout()
                for spec in specs[i:i + columns]:
                    line.addWidget(self._make(spec), 1)
                stack.addLayout(line)
        stack.addStretch()
        self.scroll.setWidget(content)
        self._arm(False)
        self.connect_feed(self.owner._serial_feed)

    def _make(self, spec):
        key, kind = spec['id'], spec['type']
        unit = spec.get('unit', '')
        if kind == 'button':
            action = QPushButton(spec['label'])
            self._action(key, action)
            return action
        frame, box = card()
        title = label(spec['label'], panelTitle=True)
        title.setToolTip(spec.get('field', key))
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        box.addLayout(row(title, label(unit, muted=True)))
        if kind == 'gauge':
            control = Gauge(spec)
        elif kind == 'indicator':
            control = Badge('等待数据')
            control.setAlignment(Qt.AlignCenter)
        elif kind == 'value':
            control = label('—', metric=True)
            control.setAlignment(Qt.AlignCenter)
            control.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        elif kind == 'plot':
            control = PlotWidget()
            data = PlotModel()
            data.set_pattern(r'(\S+)')
            self._plots[key] = data
            control.set_model(data)
            control.setMinimumHeight(192)
        else:
            if kind == 'slider':
                control = QSlider(Qt.Horizontal)
            else:
                control = QDoubleSpinBox()
                control.setDecimals(spec.get('decimals', 0))
                control.setSingleStep(10 ** -control.decimals())
            control.setRange(spec['min'], spec['max'])
            control.setValue(spec.get('default', spec['min']))
            self.controls[key] = control
            action = primary(QPushButton('发送'), 'send')
            self._action(key, action)
            preview = label('', muted=True)
            preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            def update():
                data = self.model.command(key, control.value())
                text = data.decode('utf8').rstrip('\r\n')
                preview.setText(text)
                action.setToolTip(data.hex(' '))
            control.valueChanged.connect(update)
            update()
            box.addWidget(control)
            box.addLayout(row(preview, action))
            return frame
        self.controls[key] = control
        if kind == 'indicator':
            box.addStretch()
            box.addWidget(control, 0, Qt.AlignCenter)
            box.addStretch()
        else:
            box.addWidget(control, 1)
        return frame

    def _action(self, key, button):
        self.actions[key] = button
        if key not in self.controls:
            data = self.model.command(key)
            button.setToolTip(data.decode('utf8', 'replace').strip() + '\n' + data.hex(' '))
        button.clicked.connect(lambda: self._send(key))

    def _arm(self, enabled):
        if enabled and self._demo:
            self._clear_readings()
        for action in self.actions.values():
            action.setEnabled(enabled)
        if enabled:
            self.status.setText(f'已启用 {self.owner._connected_port} · 点击按钮将立即发送，改变数值不会自动发送。')
        elif self.model:
            self.status.setText('只读 · 核对指令和主串口后勾选「启用控制」。')

    def _send(self, key):
        owner = self.owner
        sender = owner._sender
        if (not self.armed.isChecked() or not sender or owner._serial_closing is not None
                or self._feed is None or self._feed is not owner._serial_feed):
            self.status.setText('请核对主串口并启用控制')
            return
        if (owner._modbus_blocks_serial() or owner._flash_busy or owner._tx_pending
                or owner._rx_capture is not None or owner._timer_active or owner._fwd is not None):
            self.status.setText('串口正忙，未发送。请先结束占用任务。')
            return
        try:
            value = self.controls[key].value() if key in self.controls else None
            raw = self.model.command(key, value)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        future = owner._submit_tx(lambda: sender.send_bytes(raw),
                                  dict(source='panel', data=raw, log=raw.hex(' '), key=key))
        if future is not None:
            self.status.setText('待发送 · ' + raw.hex(' ')[:80])

    def sent(self, key, size, error):
        self.status.setText('发送失败 ' + error if error else f'{key} · 已发送 {size} 字节，设备状态以回包为准')

    def _clear_readings(self):
        self._demo = False
        if not self.model:
            return
        self.model.reset()
        for spec in self.model.widgets:
            key = spec['id']
            if spec['type'] == 'plot':
                self._plots[key].clear()
                self.controls[key].reset_view()
            elif spec['type'] == 'gauge':
                self.controls[key].reading = None
                self.controls[key].update()
            elif spec['type'] == 'value':
                self.controls[key].setText('—')
            elif spec['type'] == 'indicator':
                self.controls[key].show_value('等待数据', 'muted')

    def disconnect_feed(self):
        self.timer.stop()
        if self._feed:
            self._feed.detach(self._buffer)
        self._feed = self._buffer = None
        self.armed.setChecked(False)
        self.armed.setEnabled(False)
        self._clear_readings()

    def connect_feed(self, feed):
        self.disconnect_feed()
        if feed is None or not self.model:
            return
        self._feed, self._buffer = feed, SerialBuffer()
        self._lost = 0
        self._feed.attach(self._buffer)
        self.armed.setEnabled(True)
        self.timer.start()

    def _pump(self):
        if self._buffer is None:
            return
        entries, lost, _, _ = self._buffer.drain()
        if lost != self._lost:
            self._clear_readings()
            self._lost = lost
            self.status.setText(f'面板缓冲丢失 {lost} 字节，请核对数据')
        changed = {}
        for stamp, direction, data in entries:
            if direction == 'RX':
                if self._demo:
                    self._clear_readings()
                    self.status.setText('主串口实时数据 · 当前只读')
                changed.update(self.model.feed(data, lambda sample: self._sample(sample, stamp)))
        if changed:
            self._display(changed)

    def _sample(self, sample, stamp):
        for spec in self.model.widgets:
            if spec['type'] == 'plot' and spec['field'] in sample:
                self._plots[spec['id']].feed_line(str(sample[spec['field']]), stamp)

    def _display(self, values):
        for spec in self.model.widgets:
            if spec.get('field') not in values:
                continue
            value = values[spec['field']]
            control = self.controls[spec['id']]
            if spec['type'] == 'value':
                control.setText(f'{value:.7g}')
            elif spec['type'] == 'indicator':
                on = value == spec.get('on', 1)
                control.show_value('●  开' if on else '○  关', 'ok' if on else 'muted')
            elif spec['type'] == 'gauge':
                control.reading = value
                control.update()
            elif spec['type'] == 'plot':
                control.refresh()
