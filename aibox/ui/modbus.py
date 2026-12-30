"""Modbus 工作台。每次仅一个后台事务，轮询只能读，RTU 独占串口。"""
import json
import threading

from PySide6.QtCore import QTimer, Signal, Qt
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QComboBox, QHeaderView, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from aibox.ui.panels import Badge, OutputPanel, Section, form, hint, primary, row, split
from aibox.ui.table_visuals import DataCellDelegate
from aibox.core.modbus import ModbusClient, build_request, decode_registers


class ModbusPage(QWidget):
    finished = Signal(object, str)
    ownership_changed = Signal()

    def __init__(self, parent_window):
        super().__init__()
        self.window_owner = parent_window
        self.client_factory = ModbusClient
        self._client = None
        self._thread = None
        self._busy = False
        self._closed = False
        self._rtu_reserved = False
        self._polling = False
        self._names = {}
        self._last_result = None
        self._poll_request = None
        layout = QVBoxLayout(self)
        self.parameters = QWidget()
        groups = QHBoxLayout(self.parameters)
        groups.setContentsMargins(0, 0, 0, 0)
        connection = Section('连接', 'network', 'accent')
        request = Section('读写参数', 'workflow', 'tx')
        self.interpretation = Section('数值解释', 'activity', 'violet')
        self.connection_form, self.request_form, decoding = form(), form(), form()
        for panel, fields in ((connection, self.connection_form), (request, self.request_form),
                              (self.interpretation, decoding)):
            panel.body.addLayout(fields)
            panel.body.addStretch()
            groups.addWidget(panel, 1)
        self.fields = {}
        definitions = [
            ('mode', '连接模式', ('tcp', 'rtu'), 'tcp'),
            ('host', 'TCP 主机', None, '127.0.0.1'), ('tcp_port', 'TCP 端口', None, '502'),
            ('port', 'RTU 串口', None, ''), ('baud', 'RTU 波特率', None, '9600'),
            ('parity', 'RTU 校验（数据位固定 8）', ('E', 'N', 'O'), 'E'),
            ('stopbits', 'RTU 停止位', ('1', '2'), '1'), ('timeout', '超时（秒，0.05–30）', None, '2'),
            ('unit', '站号（RTU 1–247；TCP 0–255）', None, '1'),
            ('function', '功能码', ('01 读线圈', '02 读离散输入', '03 读保持寄存器', '04 读输入寄存器',
                                    '05 写单线圈', '06 写单寄存器', '15 写多线圈', '16 写多寄存器'), '03 读保持寄存器'),
            ('address', '起始地址（不自动解释 40001）', None, '0'),
            ('address_base', '地址基准（1 表示输入 1 → 线上 0）', ('0', '1'), '0'),
            ('count', '读取数量（写入数量取决于值数组）', None, '4'),
            ('values', '手动写入原始值（逗号分隔；线圈 0/1）', None, ''),
            ('data_type', '读取寄存器解释类型', ('u16', 'i16', 'u32', 'i32', 'f32'), 'u16'),
            ('byte_order', '每个寄存器内部字节序', ('big', 'little'), 'big'),
            ('word_order', '多寄存器字序', ('big', 'little'), 'big'),
            ('scale', '显示比例', None, '1'), ('offset', '显示偏移', None, '0'),
        ]
        labels = dict(mode='模式', host='主机', tcp_port='端口', port='串口', baud='波特率',
                      parity='校验 (8 位)', stopbits='停止位', timeout='超时 (s)', unit='站号',
                      address='起始地址', address_base='地址基准', count='读取数量', values='原始值',
                      data_type='数据类型', byte_order='字节序', word_order='字序', scale='比例', offset='偏移')
        for i, (key, description, choices, default) in enumerate(definitions):
            if key == 'port':
                from aibox.core.ports import list_ports
                widget = QComboBox()
                widget.setEditable(True)
                widget.addItems([''] + list_ports())
            elif choices:
                widget = QComboBox()
                widget.addItems(choices)
                widget.setCurrentText(default)
            else:
                widget = QLineEdit(default)
            self.fields[key] = widget
            widget.setToolTip(description)
            widget.setAccessibleName(description)
            label = labels.get(key, description)
            fields = self.connection_form if i < 8 else self.request_form if i < 14 else decoding
            if key == 'port':
                widget.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                widget.setMinimumContentsLength(5)
                self.refresh_ports_button = QPushButton('刷新')
                self.refresh_ports_button.clicked.connect(self._refresh_ports)
                self.port_row = row(widget, self.refresh_ports_button)
                fields.addRow(label, self.port_row)
            else:
                fields.addRow(label, widget)
        self.fields['values'].setPlaceholderText('逗号分隔，线圈 0/1')
        self.fields['mode'].currentTextChanged.connect(self._mode_changed)
        self.fields['function'].currentTextChanged.connect(self._function_changed)
        request.body.addWidget(hint('基准 1 表示地址 1 对应线上 0，不自动解释 40001。'))
        self.interpretation.body.addWidget(hint('换算值 = 解码值 × 比例 + 偏移。32 位类型占两个寄存器。'))
        layout.addWidget(self.parameters)
        controls = QHBoxLayout()
        self.connect_button = primary(QPushButton('连接'), 'link')
        self.connect_button.clicked.connect(self.toggle_connection)
        self.read_button = QPushButton('读取一次')
        self.read_button.clicked.connect(lambda: self.request(False))
        self.write_button = QPushButton('写入一次（手动）')
        self.write_button.clicked.connect(lambda: self.request(True))
        self.poll_button = QPushButton('开始轮询读取')
        self.poll_button.clicked.connect(self.toggle_poll)
        self.interval = QSpinBox()
        self.interval.setRange(100, 3600000)
        self.interval.setValue(1000)
        self.interval.setSuffix(' ms')
        self.copy_button = QPushButton('复制结果')
        self.copy_button.clicked.connect(self.copy_result)
        for widget in (self.connect_button, self.read_button, self.write_button, self.poll_button, self.interval, self.copy_button):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self.state_label = hint('恢复工程不会自动连接、轮询或写入')
        self.link_status = Badge('未连接')
        self.count_status = Badge('0 项')
        self.duration = Badge('耗时 —')
        layout.addLayout(row(self.link_status, self.state_label, self.duration))
        values = Section('最近读取', 'activity', 'rx', self.count_status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['地址', '名称（双击编辑）', '原始值 / HEX', '换算值'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setItemDelegate(DataCellDelegate(self.table, mono=(0, 2, 3), columns={0:'accent', 2:'rx', 3:'violet'}))
        values.body.addWidget(self.table, 1)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setMaximumBlockCount(500)
        log = OutputPanel('事务记录', self.diagnostics, '连接后手动操作。写入仅发送一次，不自动重试。')
        layout.addWidget(split(values, log, (3, 2)), 1)
        layout.addWidget(hint('RTU 独占串口，需先关闭原始串口及透传。写入仅接受原始整数，不自动重试。停止轮询后可按站号、功能码和线上地址保存名称。'))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._poll_read)
        self.finished.connect(self._finish)
        self._mode_changed()
        self._function_changed()

    def _mode_changed(self):
        rtu = self.value('mode') == 'rtu'
        for key in ('host', 'tcp_port'):
            self.connection_form.setRowVisible(self.fields[key], not rtu)
        self.connection_form.setRowVisible(self.port_row, rtu)
        for key in ('baud', 'parity', 'stopbits'):
            self.connection_form.setRowVisible(self.fields[key], rtu)

    def _function_changed(self):
        code = self.value('function')[:2]
        self._write_mode = code in ('05', '06', '15', '16')
        self.request_form.setRowVisible(self.fields['count'], not self._write_mode)
        self.request_form.setRowVisible(self.fields['values'], self._write_mode)
        self.interpretation.setVisible(code in ('03', '04'))
        self._update_controls()

    @property
    def owns_serial(self):
        return self._rtu_reserved

    @property
    def active(self):
        return self._busy or self._polling or self._rtu_reserved or self._client is not None

    def value(self, key):
        widget = self.fields[key]
        return widget.currentText() if isinstance(widget, QComboBox) else widget.text()

    def _refresh_ports(self):
        from aibox.core.ports import list_ports
        widget = self.fields['port']
        current = widget.currentText()
        widget.clear()
        widget.addItems([''] + list_ports())
        widget.setCurrentText(current)

    @staticmethod
    def integer(value):
        try:
            return int(value.strip(), 0)
        except ValueError:
            return int(value.strip(), 10)

    def _connection_parameters(self):
        rtu = self.value('mode') == 'rtu'
        return dict(mode=self.value('mode'), host=self.value('host').strip(),
                    tcp_port=502 if rtu else self.integer(self.value('tcp_port')),
                    port=self.value('port').strip(), baud=self.integer(self.value('baud')) if rtu else 9600, parity=self.value('parity'),
                    stopbits=int(self.value('stopbits')), timeout=float(self.value('timeout')))

    def _request_parameters(self):
        function = int(self.value('function').split()[0], 10)
        values = None
        if function in (5, 6, 15, 16):
            parts = self.value('values').replace('，', ',').split(',')
            if any(not part.strip() for part in parts):
                raise ValueError('写入值不能为空，逗号之间必须有原始数值')
            values = [self.integer(part) for part in parts]
        args = dict(unit=self.integer(self.value('unit')), function=function, address=self.integer(self.value('address')),
                    count=self.integer(self.value('count')) if values is None else len(values), values=values, address_base=int(self.value('address_base')))
        build_request(**{key: value for key, value in args.items() if key != 'unit'})
        try:
            interpretation = dict(data_type=self.value('data_type'), byte_order=self.value('byte_order'),
                                  word_order=self.value('word_order'), scale=float(self.value('scale')),
                                  offset=float(self.value('offset')))
            decode_registers([], **interpretation)
        except ValueError:
            # Keep valid export metadata, but hidden conversion fields cannot block a coil read.
            if function in (3, 4):
                raise
            interpretation = {}
        if function in (3, 4) and interpretation['data_type'] in ('u32', 'i32', 'f32') and args['count'] % 2:
            raise ValueError('32 位类型要求读取数量为偶数')
        return args, interpretation

    def _log(self, direction, text):
        writer = self.window_owner._writer
        if writer is not None:
            try:
                writer.push(direction, text)
            except RuntimeError:
                pass  # 窗口退出时写入器可能已经排空关闭。

    def _start(self, action):
        self._busy = True
        self._update_controls()

        def work():
            try:
                result, error = action(), ''
            except Exception as exc:
                result, error = None, str(exc)
            if self._closed:
                if result and result.get('client'):
                    result['client'].close()
                return
            try:
                self.finished.emit(result, error)
            except RuntimeError:
                if result and result.get('client'):
                    result['client'].close()
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()

    def toggle_connection(self):
        if self._busy:
            return
        if self._client is not None:
            self.stop_poll()
            self._client.close()
            self._client = None
            self._rtu_reserved = False
            self.state_label.setText('已断开')
            self._publish()
            self._update_controls()
            return
        try:
            params = self._connection_parameters()
            owner = self.window_owner
            if owner._workspace_switching or owner._flash_busy or owner._automation_active():
                raise ValueError('工程切换或烧录任务进行中')
            if params['mode'] == 'rtu':
                if owner.reconnect.active:
                    raise ValueError('请先取消串口重连')
                conflict = owner.serial_conflict(params['port'])
                if conflict:
                    raise ValueError(conflict)
            if params['mode'] == 'rtu' and (owner._reader is not None or owner._sender is not None or owner._fwd is not None or owner._timer_active or owner.esp_page.active or owner._automation_active()):
                raise ValueError('请先关闭原始串口、透传及定时发送')
            if params['mode'] == 'rtu' and owner._bridge is not None and owner._bridge._lock.locked():
                raise ValueError('AI 命令桥正在处理请求，请稍后重试')
            client = self.client_factory(**params, logger=self._log)
        except (ValueError, OSError) as exc:
            self.state_label.setText('连接失败：%s' % exc)
            return
        self._rtu_reserved = params['mode'] == 'rtu'
        self._publish()
        self.state_label.setText('连接中…')

        def action():
            try:
                if params['mode']=='rtu':owner.wait_serial_release()
                client.connect()
                return dict(kind='connect', client=client)
            except BaseException:
                client.close()
                raise
        self._start(action)

    def request(self, write=False, snapshot=None):
        if self._busy or self._client is None:
            return
        try:
            args, interpretation = snapshot if snapshot is not None else self._request_parameters()
            if write != (args['function'] in (5, 6, 15, 16)):
                raise ValueError('请选择与读取/写入按钮对应的功能码')
        except ValueError as exc:
            self.state_label.setText('参数错误：%s' % exc)
            self.stop_poll()
            return
        client = self._client

        def action():
            result = client.execute(**args)
            if args['function'] in (3, 4):
                result['decoded_values'] = decode_registers(result['values'], **interpretation)
                result['register_width'] = 2 if interpretation['data_type'] in ('u32', 'i32', 'f32') else 1
            elif args['function'] in (1, 2):
                result['decoded_values'] = result['values']
                result['register_width'] = 1
            result['interpretation'] = interpretation
            self._log('MODBUS', json.dumps(result, ensure_ascii=False, allow_nan=False))
            return dict(kind='request', result=result)
        self._start(action)

    def toggle_poll(self):
        if self._polling:
            self.stop_poll()
            return
        try:
            args, interpretation = self._request_parameters()
            if args['function'] not in (1, 2, 3, 4) or self._client is None:
                raise ValueError('轮询仅支持已连接设备的读取功能 01/02/03/04')
            self._poll_request = (args, interpretation)
            self._polling = True
            self._update_controls()
            self._poll_read()
        except ValueError as exc:
            self.state_label.setText(str(exc))

    def _poll_read(self):
        if self._polling:
            self.request(False, self._poll_request)

    def stop_poll(self):
        self._polling = False
        self._timer.stop()
        self._update_controls()

    def _finish(self, result, error):
        if self._closed:
            if result and result.get('client'):
                result['client'].close()
            return
        self._busy = False
        if error:
            self.stop_poll()
            self.state_label.setText('请求失败：%s' % error)
            self.diagnostics.appendPlainText(error)
            self._log('MODBUS', json.dumps(dict(error=error, mode=self.value('mode')), ensure_ascii=False))
            if self._client is None or not self._client.connected:
                self._client = None
                self._rtu_reserved = False
        elif result['kind'] == 'connect':
            self._client = result['client']
            self.state_label.setText('已连接；不会自动发送')
        else:
            response = result['result']
            self._last_result = response
            self.duration.show_value(f"{response['elapsed_ms']:.2f} ms", 'violet')
            self.state_label.setText('完成：功能 %02d，%.2f ms%s' % (response['function'], response['elapsed_ms'], '；写入应答已确认' if response.get('acknowledged') else ''))
            self.diagnostics.appendPlainText(json.dumps(response, ensure_ascii=False))
            if 'values' in response:
                self._render(response)
            if self._polling:
                self._timer.start(self.interval.value())
        self._publish()
        self._update_controls()

    def _collect_names(self):
        for row in range(self.table.rowCount()):
            address, label = self.table.item(row, 0), self.table.item(row, 1)
            if address and label:
                self._names[address.data(Qt.UserRole) or address.text()] = label.text()

    def _render(self, result):
        self._collect_names()
        width = result['register_width']
        values = result['decoded_values']
        self.count_status.show_value(f"{len(values)} 项 · 站号 {result['unit']}", 'rx')
        self.table.setRowCount(len(values))
        for row, value in enumerate(values):
            address = str(result['address'] + row * width)
            name_key = '%d:%d:%d' % (result['unit'], result['function'], result['wire_address'] + row * width)
            raw = result['values'][row * width:(row + 1) * width]
            strings = [address, self._names.get(name_key, ''), ', '.join('0x%04X' % v for v in raw), str(value)]
            for column, text in enumerate(strings):
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setData(Qt.UserRole, name_key)
                if column != 1:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(row, column, item)

    def copy_result(self):
        if self._last_result is not None:
            QApplication.clipboard().setText(json.dumps(self._last_result, ensure_ascii=False, indent=2, allow_nan=False))

    def _update_controls(self):
        connected = self._client is not None
        self.connect_button.setText('断开' if connected else '连接')
        self.connect_button.setEnabled(not self._busy and not self._polling)
        ready = connected and not self._busy and not self._polling
        self.read_button.setEnabled(ready and not self._write_mode)
        self.write_button.setEnabled(ready and self._write_mode)
        self.poll_button.setEnabled(self._polling or (ready and not self._write_mode))
        if self._polling:
            self.link_status.show_value('轮询中', 'rx')
        elif connected:
            self.link_status.show_value('已连接', 'ok')
        else:
            self.link_status.show_value('连接中' if self._busy else '未连接', 'accent' if self._busy else 'muted')
        self.poll_button.setText('停止轮询' if self._polling else '开始轮询读取')
        self.parameters.setEnabled(not self._busy and not self._polling)
        # 连接时锁定传输参数，避免界面与实际连接不一致。
        for key in ('mode', 'host', 'tcp_port', 'port', 'baud', 'parity', 'stopbits', 'timeout'):
            self.fields[key].setEnabled(not connected)
        self.copy_button.setEnabled(self._last_result is not None)
        self.refresh_ports_button.setEnabled(not connected and not self._busy)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers if self._busy or self._polling else QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)

    def _publish(self):
        self.ownership_changed.emit()
        from aibox.core.runtime_info import update_runtime_modbus
        update_runtime_modbus(dict(connected=self._client is not None, reserved=self._rtu_reserved,
                                  mode=self.value('mode'), port=self.value('port'), baud=self.value('baud'),
                                  host=self.value('host'), tcp_port=self.value('tcp_port')))

    def settings(self):
        self._collect_names()
        return dict(parameters={key: self.value(key) for key in self.fields}, names=dict(self._names), interval_ms=self.interval.value())

    def restore_settings(self, settings):
        if self.active or not isinstance(settings, dict):
            return
        defaults = {'mode': 'tcp', 'host': '127.0.0.1', 'tcp_port': '502', 'port': '', 'baud': '9600', 'parity': 'E',
                    'stopbits': '1', 'timeout': '2', 'unit': '1', 'function': '03 读保持寄存器', 'address': '0', 'address_base': '0',
                    'count': '4', 'values': '', 'data_type': 'u16', 'byte_order': 'big', 'word_order': 'big', 'scale': '1', 'offset': '0'}
        parameters = settings.get('parameters', {})
        parameters = parameters if isinstance(parameters, dict) else {}
        for key, widget in self.fields.items():
            value = str(parameters.get(key, defaults[key]))
            if isinstance(widget, QComboBox):
                widget.setCurrentText(value if widget.isEditable() or widget.findText(value) >= 0 else defaults[key])
            else:
                widget.setText(value)
        names = settings.get('names', {})
        self._names = {str(k): str(v) for k, v in names.items()} if isinstance(names, dict) else {}
        interval = settings.get('interval_ms', 1000)
        self.interval.setValue(interval if type(interval) is int and 100 <= interval <= 3600000 else 1000)
        self.table.setRowCount(0)
        self.duration.show_value('耗时 —', 'muted')
        self.count_status.show_value('0 项', 'muted')
        self._last_result = None
        self.diagnostics.clear()
        self.state_label.setText('恢复工程不会自动连接、轮询或写入')
        self._update_controls()

    def shutdown(self):
        self._closed = True
        self._timer.stop()
        self._polling = False
        if self._client is not None:
            self._client.close()
            self._client = None
        self._rtu_reserved = False
        self._publish()
