"""Explicit USB HID interface selection and separate report payloads."""
from datetime import datetime
import html

from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QGridLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from aibox.core import usb_hid
from aibox.ui.panels import Badge, OutputPanel, Section, hint, primary, row, split
from aibox.ui.table_visuals import DataCellDelegate
from aibox.ui.task_page import TaskPage


def _spin(low, high, value, suffix=''):
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    box.setMinimumHeight(27)
    return box


LABELS = {'preview': '离线预览', 'read': '接收输入', 'write': '发送输出',
          'exchange': '发送并接收', 'get-feature': '读取 Feature', 'set-feature': '写入 Feature'}


class HIDPage(TaskPage):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.devices = []
        root = QVBoxLayout(self)
        self.vid, self.pid = QLineEdit(), QLineEdit()
        for widget, label in ((self.vid, 'VID'), (self.pid, 'PID')):
            widget.setPlaceholderText(label + ' · 十六进制')
            widget.setMaximumWidth(145)
            widget.textChanged.connect(self.reset_list)
        self.scan = primary(QPushButton('枚举接口'), 'activity')
        self.scan.clicked.connect(lambda: self.run('list'))
        self.badge = Badge('未选择')
        top = Section('USB HID 接口', 'chip', 'violet', self.vid, self.pid, self.scan, self.badge)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(['VID / PID', '设备', '序列号', '接口', '用途页 / 用途', '接口编号'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setItemDelegate(DataCellDelegate(self.table, mono=(0, 4, 5), columns={0:'accent', 4:'violet'}))
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.itemSelectionChanged.connect(self.controls)
        top.body.addWidget(self.table, 1)
        top.body.addWidget(hint('先枚举再选中一个调试接口。设备变更后请重新枚举。键鼠、系统控制和认证接口不用于调试。'))
        self.table.setMinimumHeight(70)
        top.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        top.setMinimumHeight(147)
        top.setMaximumHeight(182)
        root.addWidget(top, 1)

        panel = Section('报告参数与 HEX 数据', 'commands', 'tx')
        self.report_id = _spin(0, 255, 0)
        self.length = _spin(1, 4096, 64, ' 字节')
        self.count = _spin(1, 128, 1)
        self.timeout = _spin(1, 60000, 2000, ' ms')
        self.input_id = _spin(-1, 255, -1)
        self.input_length = _spin(0, 4096, 0, ' 字节')
        self.input_id.setSpecialValueText('同输出')
        self.input_length.setSpecialValueText('同输出')
        fields = QGridLayout()
        for index, (label, field) in enumerate((('Report ID', self.report_id), ('数据长度', self.length),
                                               ('接收份数', self.count), ('接收超时', self.timeout),
                                               ('应答 ID', self.input_id), ('应答上限', self.input_length))):
            r, c = divmod(index, 2)
            field.setAccessibleName(label)
            fields.addWidget(QLabel(label), r, c * 2)
            fields.addWidget(field, r, c * 2 + 1)
            fields.setColumnStretch(c * 2 + 1, 1)
        panel.body.addLayout(fields)
        self.pad = QCheckBox('不足时末尾补 00')
        panel.body.addLayout(row(self.pad, None, QLabel('长度不含 ID，无编号填 0')))
        self.hex_input = QPlainTextEdit()
        self.hex_input.setPlaceholderText('仅填 HEX 数据区，如 A1 02。请按设备协议配置长度。')
        panel.body.addWidget(self.hex_input, 1)
        grid = QGridLayout()
        self.actions = {}
        for index, key in enumerate(('preview', 'read', 'write', 'exchange', 'get-feature', 'set-feature')):
            button = QPushButton(LABELS[key])
            if key == 'preview':
                primary(button, 'file')
            button.clicked.connect(lambda checked=False, action=key: self.run(action))
            button.setMinimumHeight(27)
            self.actions[key] = button
            grid.addWidget(button, index // 3, index % 3)
        panel.body.addLayout(grid)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        log = OutputPanel('报告记录', self.output, '离线预览会显示完整输出字节。接收时将 ID 和数据区分开显示。')
        self.cancel = QPushButton('取消操作')
        self.cancel.clicked.connect(self._cancel.set)
        clear = QPushButton('清空记录')
        clear.clicked.connect(self.output.clear)
        log.body.addLayout(row(clear, None, self.cancel))
        self.panes = split(panel, log)
        self.panes.setMinimumHeight(316)
        root.addWidget(self.panes, 2)
        root.addWidget(hint('应答参数仅用于「发送并接收」。接收份数仅用于「接收输入」。每次操作结束后释放接口，不自动重发。'))
        self.activity_changed.connect(self.controls)
        self.controls()

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.devices[rows[0].row()] if rows and rows[0].row() < len(self.devices) else None

    def reset_list(self):
        self.devices.clear()
        self.table.setRowCount(0)
        self.controls()

    def controls(self):
        idle = not self.active
        current = self.selected()
        for widget in (self.scan, self.vid, self.pid, self.table, self.report_id, self.length, self.pad,
                       self.hex_input, self.count, self.timeout, self.input_id, self.input_length):
            widget.setEnabled(idle)
        for action, button in self.actions.items():
            button.setEnabled(idle and (action == 'preview' or current is not None))
        self.cancel.setEnabled(not idle)
        if not idle:
            self.badge.show_value('执行中', 'accent')
        elif current:
            self.badge.show_value(current['vid'] + ' / ' + current['pid'], 'rx')
        else:
            self.badge.show_value(f'{len(self.devices)} 个接口' if self.devices else '未选择', 'muted')

    def parameters(self, action):
        if action == 'list':
            return dict(action=action, **{k: e.text().strip() for k, e in (('vid', self.vid), ('pid', self.pid))
                                          if e.text().strip()})
        p = dict(action=action, report_id=self.report_id.value(), length=self.length.value())
        if action != 'preview':
            current = self.selected()
            if not current:
                raise ValueError('请选择当前枚举列表里的具体接口')
            p.update(device=current['device'], timeout_ms=self.timeout.value())
        if action in usb_hid.WRITES or action == 'preview':
            p.update(hex=self.hex_input.toPlainText(), pad=self.pad.isChecked())
        if action == 'read':
            p['count'] = self.count.value()
        if action == 'exchange':
            if self.input_id.value() >= 0:
                p['input_id'] = self.input_id.value()
            if self.input_length.value():
                p['input_length'] = self.input_length.value()
        return p

    def run(self, action):
        if self.active:
            return
        try:
            p = self.parameters(action)
            options = usb_hid.validate(p)
            if action == 'list':
                self.reset_list()
            if action != 'preview' and (self.owner._automation_active() or self.owner._workspace_switching):
                raise ValueError('请先结束自动化任务或工程切换')
            if action in usb_hid.WRITES:
                current = self.selected()
                data = options['payload']
                text = (f"{LABELS[action]} · {current['product']} · {current['vid']} / {current['pid']}\n"
                        f"接口 {current['interface']} · {current['device']}\n"
                        f"Report ID {options['report_id']} · {len(data)} 字节\n"
                        f"{data[:32].hex(' ').upper()}{' …' if len(data) > 32 else ''}\n确认向所选设备发送？")
                if QMessageBox.question(self, '确认 HID 写入', html.escape(text),
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            self.start_task(lambda: usb_hid.execute(p, cancel=self._cancel))
        except ValueError as exc:
            self.output.appendPlainText(str(exc))

    def on_result(self, result, error):
        stamp = datetime.now().strftime('%H:%M:%S')
        if error:
            self.output.appendPlainText(f'{stamp}  {error}')
            return
        action = result['action']
        if action == 'list':
            self.devices = result['devices']
            self.table.setRowCount(len(self.devices))
            for r, dev in enumerate(self.devices):
                values = (dev['vid'] + ' / ' + dev['pid'], dev['product'] or dev['manufacturer'] or '—',
                          dev['serial'] or '—', str(dev['interface']), f"{dev['usage_page']:04X} / {dev['usage']:04X}",
                          dev['device'])
                for c, value in enumerate(values):
                    cell = QTableWidgetItem(value)
                    cell.setToolTip(value)
                    self.table.setItem(r, c, cell)
            self.table.clearSelection()
            self.output.appendPlainText(f'{stamp}  枚举完成 · 可选接口 {len(self.devices)} 个')
            return
        if action == 'preview':
            self.output.appendPlainText(f"{stamp}  离线预览 · 含 ID  {result['wire_hex']}")
            return
        if action == 'exchange':
            self.output.appendPlainText(f"{stamp}  TX · ID {result['sent_report_id']}  {result['sent_hex']}")
        direction = 'TX' if action in ('set-feature', 'write') else 'RX'
        for report in result.get('reports', [result]):
            self.output.appendPlainText(f"{stamp}  {direction} · {LABELS[action]} · ID {report['report_id']} · "
                                        f"{report['payload_bytes']} 字节  {report['hex']}")
