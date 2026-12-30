"""ESP 烧录页面，任务前释放原始串口，完成后可恢复原监听。"""
import json
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView,
    QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout)
from aibox.core.esp import CHIPS, BEFORE, AFTER, build_commands, run_esp
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, form, hint, primary, split
from aibox.ui.table_visuals import DataCellDelegate


class ESPPage(TaskPage):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.runner = run_esp
        self._resume = None
        layout = QVBoxLayout(self)
        self.parameters = Section('芯片与串口', 'chip', 'violet')
        fields = form()
        self.parameters.body.addLayout(fields)
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setMinimumContentsLength(6)
        self.port.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        from aibox.core.ports import list_ports
        self.port.addItems([''] + list_ports())
        self.chip = QComboBox(); self.chip.addItems(CHIPS)
        self.baud = QLineEdit('460800')
        self.before = QComboBox(); self.before.addItems(BEFORE)
        self.after = QComboBox(); self.after.addItems(AFTER)
        self.limit = QSpinBox(); self.limit.setRange(1, 128); self.limit.setValue(16); self.limit.setSuffix(' MiB（预检查上限）')
        self.verify = QCheckBox('烧录后另行读取校验（可能再次复位进入下载模式）'); self.verify.setChecked(True)
        self.resume = QCheckBox('任务结束后恢复原始串口监听（不恢复定时发送或透传）'); self.resume.setChecked(True)
        for label, field in (('串口', self.port), ('芯片', self.chip), ('烧录波特率', self.baud), ('进入方式', self.before), ('完成复位', self.after), ('容量限制', self.limit)):
            fields.addRow(label, field)
        fields.addRow(self.verify)
        fields.addRow(self.resume)
        self.files = QTableWidget(0, 2)
        self.files.setHorizontalHeaderLabels(['Flash 地址 (0x…)', 'BIN 文件'])
        self.files.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.files.horizontalHeader().setStretchLastSection(True)
        self.files.setAlternatingRowColors(True)
        self.files.setItemDelegate(DataCellDelegate(self.files, mono=(0,), columns={0:'violet'}))
        self.parameters.body.addWidget(self.files, 1)
        rows = QHBoxLayout()
        add = QPushButton('添加 BIN…')
        add.clicked.connect(self.choose_file)
        remove = QPushButton('移除选中')
        remove.clicked.connect(self.remove_files)
        rows.addWidget(add)
        rows.addWidget(remove)
        self.parameters.body.addLayout(rows)
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(2000)
        results = OutputPanel('ESP 操作记录', self.output, '检测芯片后，可在此查看 Flash 容量、进度和校验结果。')
        self.state = Badge('待操作')
        results.head.insertWidget(3, self.state)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        results.body.addWidget(self.progress_bar)
        self.buttons = {}
        actions = QGridLayout()
        for i, (action, label) in enumerate((('detect', '检测芯片 / Flash'), ('verify', '只校验'),
                                              ('flash', '烧录并校验'), ('erase', '擦除整片 Flash'))):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, op=action: self.run(op))
            actions.addWidget(button, i // 2, i % 2)
            self.buttons[action] = button
        primary(self.buttons['detect'], 'chip')
        self.buttons['erase'].setProperty('variant', 'danger')
        self.verify.toggled.connect(self._verify_label)
        self.cancel = QPushButton('取消任务')
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self._cancel.set)
        results.body.addWidget(self.cancel)
        results.body.addLayout(actions)
        layout.addWidget(split(self.parameters, results), 1)
        layout.addWidget(hint('ESP8266 / ESP32 / S2 / S3 / C3。地址以工程构建产物为准，不自动套用通用地址。擦除为独立手动操作。'))
        self.activity_changed.connect(self._controls)
        self.progress.connect(self._progress)

    def _verify_label(self, checked):
        self.buttons['flash'].setText('烧录并校验' if checked else '烧录（不回读）')

    def add_file(self, path, address='0x0'):
        row = self.files.rowCount(); self.files.insertRow(row)
        self.files.setItem(row, 0, QTableWidgetItem(str(address))); self.files.setItem(row, 1, QTableWidgetItem(str(path)))

    def choose_file(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '添加 ESP BIN（地址需按工程修改）', '', 'BIN (*.bin *.BIN)')
        for path in paths:
            self.add_file(path)

    def remove_files(self):
        if self.active:
            return
        for row in sorted({item.row() for item in self.files.selectedItems()}, reverse=True):
            self.files.removeRow(row)

    def options(self):
        files = []
        for row in range(self.files.rowCount()):
            address = self.files.item(row, 0); path = self.files.item(row, 1)
            if address is None or path is None:
                raise ValueError('固件地址和路径不能为空')
            files.append((int(address.text().strip(), 0), path.text().strip()))
        return dict(port=self.port.currentText().strip(), files=files, chip=self.chip.currentText(), baud=int(self.baud.text()),
                    before=self.before.currentText(), after=self.after.currentText(), verify=self.verify.isChecked(), limit=self.limit.value() * 1024 ** 2)

    def run(self, action):
        if self.active:
            return
        try:
            options = self.options()
            build_commands(action, **options)
            owner = self.owner
            if owner.reconnect.active:
                raise ValueError('请先取消串口重连')
            if owner._workspace_switching or owner._flash_busy or owner.modbus_page.owns_serial or owner._automation_active():
                raise ValueError('请先结束烧录、工程切换或断开 Modbus RTU')
            if owner._bridge is not None and owner._bridge._lock.locked():
                raise ValueError('AI 命令桥正在处理请求')
            conflict = owner.serial_conflict(options['port'], allow_main=True)
            if conflict:
                raise ValueError(conflict)
            self._resume = None
            if owner._reader is not None:
                if self.resume.isChecked():
                    self._resume = {key: widget.currentText() for key, widget in (('port', owner.port_box), ('baud', owner.baud_box), ('data', owner.databits_box), ('stop', owner.stopbits_box), ('parity', owner.parity_box))}
                owner.handle_close()
            self.output.clear(); self.progress_bar.setValue(0)
            writer = owner._writer

            def log(text):
                self.progress.emit(text)
                if writer is not None:
                    try:
                        writer.push('ESP', text.replace('\r', '\\r').replace('\n', '\\n'))
                    except RuntimeError:
                        pass
            def work():
                owner.wait_serial_release(self._cancel)
                return self.runner(action, **options, cancel=self._cancel, output=log)
            self.start_task(work)
        except (OSError, ValueError, TypeError) as exc:
            self.state.show_value('无法执行', 'error')
            self.output.setPlainText(str(exc))

    def _controls(self):
        if self.active:
            self.state.show_value('执行中', 'accent')
        self.parameters.setEnabled(not self.active); self.files.setEnabled(not self.active)
        for button in self.buttons.values():
            button.setEnabled(not self.active)
        self.cancel.setEnabled(self.active)
        self.owner._modbus_ownership_changed()
        from aibox.core.runtime_info import update_runtime_esp
        update_runtime_esp(dict(active=self.active, port=self.port.currentText()))

    def _progress(self, text):
        if self._closed:
            return
        import re
        self.output.appendPlainText(text.replace('\r', '\n'))
        percentages = re.findall(r'(\d+)\s*%', text)
        if percentages:
            self.progress_bar.setValue(min(99, int(percentages[-1])))

    def on_result(self, result, error):
        self._controls()
        if not error and result.get('ok'):
            self.state.show_value('已校验' if result.get('verified') else '已完成', 'ok')
        else:
            self.state.show_result(result, error)
        self.output.appendPlainText(error if error else json.dumps(result, ensure_ascii=False, indent=2))
        if not error:
            self.progress_bar.setValue(100)
            if result.get('detected_flash_bytes'):
                self.limit.setValue(max(1, result['detected_flash_bytes'] // 1024 ** 2))
        if self._resume is not None:
            for key, widget in (('port', self.owner.port_box), ('baud', self.owner.baud_box), ('data', self.owner.databits_box), ('stop', self.owner.stopbits_box), ('parity', self.owner.parity_box)):
                widget.setCurrentText(self._resume[key])
            self._resume = None
            self.owner.handle_open()
            self.output.appendPlainText('原始串口恢复结果：' + self.owner.statusBar().currentMessage())

    def settings(self):
        return dict(port=self.port.currentText(), chip=self.chip.currentText(), baud=self.baud.text(), before=self.before.currentText(),
                    after=self.after.currentText(), limit_mb=self.limit.value(), verify=self.verify.isChecked(), resume=self.resume.isChecked(),
                    files=[[self.files.item(row, 0).text() if self.files.item(row, 0) else '', self.files.item(row, 1).text() if self.files.item(row, 1) else ''] for row in range(self.files.rowCount())])

    def restore_settings(self, settings):
        if self.active:
            return
        settings = settings if isinstance(settings, dict) else {}
        self.port.setCurrentText(str(settings.get('port', ''))); self.baud.setText(str(settings.get('baud', '460800')))
        for box, key, default in ((self.chip, 'chip', 'auto'), (self.before, 'before', 'default_reset'), (self.after, 'after', 'hard_reset')):
            value = str(settings.get(key, default)); box.setCurrentText(value if box.findText(value) >= 0 else default)
        limit = settings.get('limit_mb', 16); self.limit.setValue(limit if type(limit) is int else 16)
        self.verify.setChecked(bool(settings.get('verify', True))); self.resume.setChecked(bool(settings.get('resume', True)))
        self.files.setRowCount(0)
        pairs = settings.get('files', [])
        if isinstance(pairs, list):
            for pair in pairs:
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, str) for value in pair):
                    self.add_file(pair[1], pair[0])
        self.output.clear(); self.progress_bar.setValue(0)
        self.state.show_value('待操作', 'muted')
