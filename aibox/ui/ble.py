"""BLE page; all Bluetooth I/O runs outside the Qt thread."""
import json
import threading
import uuid
from time import monotonic
from aibox.core.protocol_recording import ble_logger
from aibox.core.shared_devices import ble_subscription_key
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDoubleSpinBox,QLineEdit,QPlainTextEdit,QPushButton,QSpinBox,QTreeWidget,QTreeWidgetItem,QVBoxLayout)
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, hint, primary, row, split
from aibox.ui.table_visuals import DataCellDelegate, TONE_ROLE
from aibox.core.ble import BLESession,scan


class BLEPage(TaskPage):
    shared_events = Signal(int, object, str)

    def __init__(self,owner):
        super().__init__();self.owner=owner;self.session=None;self._cursor=0;self.session_factory=BLESession;self.scanner=scan
        self.shared_link = None
        self._local_settings = None
        self._binding = 0
        self._shared_operation = None
        self._subscriptions = set()
        self._poll_pending = False
        self._next_poll = 0.
        self._poll_error = ''
        self.shared_events.connect(self._accept_events)
        layout = QVBoxLayout(self)
        self.note = hint('')
        self.connection_badge = Badge('未连接')
        devices = Section('发现与连接', 'network', 'accent', self.connection_badge)
        self.name = QLineEdit()
        self.name.setPlaceholderText('按名称过滤')
        self.service = QLineEdit()
        self.service.setPlaceholderText('可选服务 UUID')
        self.timeout = QDoubleSpinBox()
        self.timeout.setRange(0.1, 60)
        self.timeout.setValue(10)
        self.timeout.setSuffix(' s')
        self.timeout.setToolTip('扫描超时')
        self.scan_button = primary(QPushButton('扫描设备'), 'search')
        self.scan_button.clicked.connect(self.discover)
        devices.body.addLayout(row(self.name, self.service))
        devices.body.addLayout(row(self.timeout, self.scan_button))
        self.device = QComboBox()
        self.device.setEditable(True)
        self.device.setMinimumContentsLength(10)
        self.device.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.device.lineEdit().setPlaceholderText('选择设备或输入设备地址')
        self.shared_status = hint('')
        self.connect_button = QPushButton('连接')
        self.connect_button.clicked.connect(self.connect_device)
        self.disconnect_button = QPushButton('断开')
        self.disconnect_button.clicked.connect(self.disconnect_device)
        self.detach_button = QPushButton('解除绑定')
        self.detach_button.clicked.connect(lambda: self.owner.shared_connections.detach('ble'))
        devices.body.addWidget(self.shared_status)
        devices.body.addLayout(row(self.device, self.connect_button, self.disconnect_button, self.detach_button))
        device_actions = Section('特征值操作', 'commands', 'tx')
        self.characteristic = QLineEdit()
        self.characteristic.setPlaceholderText('输入特征 UUID 或从下方服务树选择')
        self.read_button = QPushButton('读取')
        self.read_button.clicked.connect(lambda: self.operation('read'))
        self.subscribe_button = QPushButton('订阅通知')
        self.subscribe_button.clicked.connect(lambda: self.operation('subscribe'))
        self.unsubscribe_button = QPushButton('停止通知')
        self.unsubscribe_button.clicked.connect(lambda: self.operation('unsubscribe'))
        device_actions.body.addLayout(row(self.characteristic, self.read_button))
        self.mode = QComboBox()
        self.mode.addItems(['HEX', '文本'])
        self.payload = QLineEdit()
        self.payload.setPlaceholderText('待发送数据')
        self.response = QCheckBox('Write Response')
        self.response.setChecked(True)
        self.chunk = QSpinBox()
        self.chunk.setRange(0, 512)
        self.chunk.setSpecialValueText('不分包')
        self.chunk.setPrefix('包大小 ')
        self.interval = QSpinBox()
        self.interval.setRange(0, 1000)
        self.interval.setSuffix(' ms')
        self.interval.setToolTip('分包发送间隔')
        self.write_button = QPushButton('写入')
        self.write_button.clicked.connect(lambda: self.operation('write'))
        device_actions.body.addLayout(row(self.mode, self.payload, self.write_button))
        device_actions.body.addLayout(row(self.response, self.chunk, self.interval))
        setup = row(devices, device_actions)
        setup.setStretch(0, 1)
        setup.setStretch(1, 1)
        layout.addLayout(setup)
        self.service_count = Badge('0 个服务')
        services = Section('GATT 服务', 'workflow', 'violet', self.service_count)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['服务 / 特征 UUID', '名称', '属性'])
        self.tree.setColumnWidth(0, 185)
        self.tree.setColumnWidth(1, 120)
        self.tree.setAlternatingRowColors(True)
        self.tree.setItemDelegate(DataCellDelegate(self.tree, mono=(0,), columns={2:'accent'}))
        self.tree.itemClicked.connect(self.select)
        self.tree.model().modelReset.connect(self._reset_counts)
        services.body.addWidget(self.tree, 1)
        services.body.addLayout(row(self.subscribe_button, self.unsubscribe_button))
        self.output = QPlainTextEdit()
        self.output.setMaximumBlockCount(1000)
        self.event_count = Badge('0 条通知')
        self._received_events = 0
        stream = OutputPanel('收发与通知', self.output, '扫描、读写结果和订阅通知将按顺序显示。')
        stream.head.insertWidget(3, self.event_count)
        layout.addWidget(split(services, stream, (11, 10)), 1)
        layout.addWidget(self.note)
        self.activity_changed.connect(self.controls)
        self.characteristic.textChanged.connect(self.controls)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.poll)
        self.controls()

    @property
    def active(self):
        return self.shared_busy or self.shared_link is not None

    @property
    def shared_busy(self):
        return self._busy or self.session is not None

    def attach_shared(self, link):
        if self._closed or self.shared_busy:
            raise ValueError('请先结束本地 BLE 连接或等待当前操作完成')
        if self.shared_link is link:
            self.refresh_shared()
            return
        if self.shared_link is not None:
            raise ValueError('请先解除当前 BLE 共享连接')
        if link.kind != 'ble' or not link.status().get('connected'):
            raise ValueError('请选择已连接的 BLE 会话')
        self._local_settings = self.settings()
        self._local_payload = self.payload.text()
        self.shared_link = link
        self._cursor = 0
        self._next_poll = 0.
        self._poll_error = ''
        self.payload.clear()
        self._restore_gatt({})
        self._show_services(link.services)
        self.activity_changed.emit()
        self.output.appendPlainText(self.shared_status.text())

    def detach_shared(self):
        if self.shared_link is None:
            return
        if self._busy and not self._closed:
            raise ValueError('请等待当前 BLE 操作完成')
        self._binding += 1
        self.shared_link = None
        self._poll_pending = False
        self._subscriptions.clear()
        self._cursor = 0
        self.tree.clear()
        self._restore_gatt(self._local_settings)
        self.payload.setText(self._local_payload)
        self._local_settings = None
        self.shared_status.clear()
        if not self._closed:
            self.output.appendPlainText('已解除绑定，恢复本地 BLE 设置')
            self.activity_changed.emit()

    def refresh_shared(self):
        if self.shared_link is not None and not self._closed:
            self.controls()

    def _connected(self):
        if self.shared_link is not None:
            return not self._poll_error and bool(self.shared_link.status().get('connected'))
        return self.session is not None and self.session.connected

    def controls(self):
        shared = self.shared_link is not None
        connected = self._connected()
        # Keep polling hidden streams. A lost shared link cannot supply more
        # events. A local session may still have buffered notifications.
        needs_events = not self._closed and (connected if shared else self.session is not None)
        if needs_events and not self.timer.isActive():
            self.timer.start()
        elif not needs_events:
            self.timer.stop()
        self.connection_badge.show_value('已连接' if connected else '未连接', 'ok' if connected else 'muted')
        self.shared_status.setVisible(shared)
        self.detach_button.setVisible(shared)
        self.detach_button.setEnabled(shared and not self._busy)
        self.note.setText('共享 BLE 的通知由 CLI 会话记录。停止通知只会解除本窗口对所选特征的订阅。'
                          if shared else 'BLE/GATT 调试。扫描后选择设备，连接后选择特征值。通知进入日志和统一时间线。经典蓝牙 SPP 请使用串口页。')
        self.disconnect_button.setText('断开共享连接…' if shared else '断开')
        for widget in (self.device, self.connect_button, self.name, self.service, self.timeout, self.scan_button):
            widget.setVisible(not shared)
        self.scan_button.setEnabled(not self.active);self.connect_button.setEnabled(not self.active)
        self.disconnect_button.setEnabled((connected if shared else self.session is not None) and not self._busy)
        for button in (self.read_button,self.write_button,self.subscribe_button,self.unsubscribe_button):button.setEnabled(connected and not self._busy)
        for widget in (self.device,self.timeout,self.name,self.service):widget.setEnabled(not self.active)
        if shared:
            state = self.shared_link.status()
            reason = state.get('lost_reason') or self._poll_error or '连接已断开'
            self.shared_status.setText(f"共享 BLE · {state.get('device', '')} · "
                                       + ('已连接' if connected else reason)
                                       + f"\nCLI 会话 {self.shared_link.session_id} · 连接 {self.shared_link.connection_id}")
            key = ble_subscription_key(self.characteristic.text().strip())
            ready = bool(connected and key and not self._busy)
            self.read_button.setEnabled(ready)
            self.write_button.setEnabled(ready)
            self.subscribe_button.setEnabled(ready and key not in self._subscriptions)
            self.unsubscribe_button.setEnabled(ready and key in self._subscriptions)

    def discover(self):
        if self.active:return
        timeout=self.timeout.value();name=self.name.text();service=self.service.text()
        def action():return dict(kind='scan',devices=self.scanner(timeout,name,service))
        self.start_task(action)

    def connect_device(self):
        if self.active:return
        device=self.device_id()
        try:session=self.session_factory(device,self.timeout.value(),logger=ble_logger(self.owner.protocol_page.capture,uuid.uuid4().hex,self.owner._writer))
        except (ValueError,TypeError) as exc:self.output.appendPlainText(str(exc));return
        def action():
            try:return dict(kind='connect',services=session.connect(),resource=session)
            except BaseException:session.close();raise
        self.start_task(action)

    def disconnect_device(self):
        if self.shared_link is not None:
            if not self._busy and self._connected():
                self.owner.shared_connections.request_disconnect('ble')
            return
        if self._busy or self.session is None:return
        session=self.session
        def action():session.close();return dict(kind='disconnect')
        self.start_task(action)

    def select(self,item,column):
        if item.parent() is not None:self.characteristic.setText(item.text(0))

    def operation(self,kind):
        if self._busy or self._closed or not self._connected():return
        characteristic = self.characteristic.text().strip()
        link = self.shared_link
        params = dict(characteristic=characteristic)
        if link is not None:
            key = ble_subscription_key(characteristic)
            subscribed = key in self._subscriptions
            if not characteristic or (kind == 'subscribe' and subscribed) or (kind == 'unsubscribe' and not subscribed):
                return
        try:
            method = 'subscribe' if kind == 'unsubscribe' else kind
            if method == 'write':
                from aibox.core.data_tools import parse_hex
                data=parse_hex(self.payload.text()) if self.mode.currentText()=='HEX' else self.payload.text().encode()
                params.update(response=self.response.isChecked(), chunk_size=self.chunk.value() or None,
                              interval_ms=self.interval.value())
                if link is not None:
                    if not data:
                        raise ValueError('请输入待发送数据')
                    params['hex_data'] = data.hex(' ')
                else:
                    params['data'] = data
            elif method == 'subscribe':
                params['enabled'] = kind == 'subscribe'
            elif method != 'read':
                return
            if link is not None:
                self._shared_operation = (self._binding, kind, key)
                action = lambda: link.call('ble_' + method, **params)
            else:
                operation = getattr(self.session, method)
                action = lambda: operation(**params)
            self.start_task(lambda: dict(kind='operation', result=action()))
        except (ValueError,TypeError) as exc:self.output.appendPlainText(str(exc))

    def on_result(self,result,error):
        if self._shared_operation is not None:
            binding, operation, key = self._shared_operation
            self._shared_operation = None
            if binding != self._binding:
                return
            if not error and operation in ('subscribe', 'unsubscribe'):
                if result['result']['subscribed']:
                    self._subscriptions.add(key)
                else:
                    self._subscriptions.discard(key)
        if error:self.output.appendPlainText(error);return
        kind=result['kind']
        if kind=='scan':
            self.device.clear()
            for item in result['devices']:self.device.addItem('%s | %s | %s dBm'%(item['device'],item['name'],item['rssi']),item['device'])
            self.output.appendPlainText(json.dumps(result['devices'],ensure_ascii=False))
        elif kind=='connect':
            self.session=result['resource'];self._cursor=0
            self._show_services(result['services'])
            self.output.appendPlainText('已连接')
        elif kind=='disconnect':self.session=None;self.tree.clear();self.output.appendPlainText('已断开')
        else:self.output.appendPlainText(json.dumps(result['result'],ensure_ascii=False))

    def _reset_counts(self):
        self._received_events = 0
        self.event_count.show_value('0 条通知', 'muted')
        self.service_count.show_value('0 个服务', 'muted')

    def _show_services(self, services):
        self.tree.clear()
        for service in services:
            root = QTreeWidgetItem([service['uuid'], service.get('description', ''), ''])
            root.setData(0, TONE_ROLE, 'violet')
            root.setToolTip(0, service['uuid'])
            self.tree.addTopLevelItem(root)
            for char in service['characteristics']:
                item = QTreeWidgetItem([char['uuid'], char.get('description', ''), ', '.join(char['properties'])])
                item.setData(0, TONE_ROLE, 'rx')
                for column in range(3):
                    item.setToolTip(column, item.text(column))
                root.addChild(item)
        self.service_count.show_value(f'{self.tree.topLevelItemCount()} 个服务', 'violet')
        self.tree.expandAll()

    def poll(self):
        if self._closed:
            return
        if self.shared_link is not None:
            if self._busy or self._poll_pending or monotonic() < self._next_poll:
                return
            self._next_poll = monotonic() + 1
            self.refresh_shared()
            if not self._connected():
                return
            self._poll_pending = True
            binding, link, cursor = self._binding, self.shared_link, self._cursor

            def fetch():
                try:
                    data, error = link.call('ble_events', after=cursor, limit=100), ''
                except Exception as exc:
                    data, error = None, str(exc) or '通知读取失败'
                try:
                    self.shared_events.emit(binding, data, error)
                except RuntimeError:
                    pass  # Window destroyed during the call.

            threading.Thread(target=fetch, daemon=True).start()
            return
        if self.session is None:return
        self._show_events(self.session.events(self._cursor))

    def _accept_events(self, binding, result, error):
        if self._closed or binding != self._binding:
            return
        self._poll_pending = False
        if error:
            self._poll_error = error
            self.output.appendPlainText('通知读取已停止：' + error)
            self.controls()
            return
        if not result.get('connected', True):
            self._poll_error = '连接已断开'
        self._show_events(result)

    def _show_events(self, result):
        self._cursor = result['next_cursor']
        if result['events']:
            self._received_events += len(result['events'])
            self.event_count.show_value(f'{self._received_events} 条通知', 'rx')
        for event in result['events']:self.output.appendPlainText(json.dumps(event,ensure_ascii=False))
        if result['lost']:self.output.appendPlainText('通知缓冲区覆盖 %s 条'%result['lost'])
        self.controls()

    def device_id(self):
        index=self.device.currentIndex()
        return self.device.itemData(index) if index>=0 and self.device.currentText()==self.device.itemText(index) else self.device.currentText().strip()

    def settings(self):
        if self._local_settings is not None:
            return self._local_settings.copy()
        return dict(device=self.device_id(),name=self.name.text(),service=self.service.text(),timeout=self.timeout.value(),characteristic=self.characteristic.text(),response=self.response.isChecked(),chunk=self.chunk.value(),interval=self.interval.value(),mode=self.mode.currentText())

    def restore_settings(self,value):
        self.device.clear();self.device.setEditText(value.get('device',''));self.name.setText(value.get('name',''));self.service.setText(value.get('service',''));self.timeout.setValue(value.get('timeout',10))
        if self.shared_link is not None:
            self._local_settings = value.copy()
            return
        if self.session is None:
            self._cursor = 0
            self.tree.clear()
            self.payload.clear()
            self.output.clear()
        self._restore_gatt(value)

    def _restore_gatt(self, value):
        self.characteristic.setText(value.get('characteristic',''));self.response.setChecked(value.get('response',True));self.chunk.setValue(value.get('chunk',0));self.interval.setValue(value.get('interval',0));self.mode.setCurrentText(value.get('mode','HEX'))

    def shutdown(self):
        self.timer.stop();super().shutdown()
        self.detach_shared()
        if self.session:
            threading.Thread(target=self.session.close,daemon=True).start()
            self.session=None
