"""HTTP/MQTT 网络调试，连接与请求后台执行，凭据仅保留在内存。"""
import json
from collections import deque
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)
from aibox.core.network_tools import http_request, MQTTSession, SENSITIVE, safe_url, safe_payload
from aibox.ui.workbench_visuals import ToolPageTabs
from aibox.ui.task_page import TaskPage
from aibox.ui.panels import Badge, OutputPanel, Section, form, highlight, hint, primary, row, split
from aibox.ui.theme import set_tone


class NetworkToolsPage(TaskPage):
    message_arrived = Signal(object)
    state_arrived = Signal(str)

    def __init__(self, owner):
        super().__init__(); self.owner = owner; self._session = None; self.http_runner = http_request; self.mqtt_factory = MQTTSession
        self.messages = deque(maxlen=500); self._last_http = None
        layout = QVBoxLayout(self); self.tabs = ToolPageTabs(); layout.addWidget(self.tabs)
        self._http_page(); self._mqtt_page()
        self.message_arrived.connect(self._message); self.state_arrived.connect(self._state)
        self.activity_changed.connect(self._controls)

    @property
    def active(self):
        return self._busy or self._session is not None

    def _http_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        request = Section('请求参数', 'tx', 'tx')
        self.http_parameters = QWidget()
        fields = form()
        self.http_parameters.setLayout(fields)
        self.method = QComboBox()
        self.method.addItems(['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'])
        self.url = QLineEdit('http://127.0.0.1:8000/')
        self.url.setAccessibleName('请求 URL')
        self.headers = highlight(QPlainTextEdit('{}'), 'JSON 对象')
        self.headers.setMaximumHeight(110)
        self.body = highlight(QPlainTextEdit(), '输入 UTF-8 文本或 JSON')
        self.body.setMinimumHeight(78)
        self.upload = QLineEdit()
        self.upload.setPlaceholderText('可选 multipart 文件')
        self.ca = QLineEdit()
        self.ca.setPlaceholderText('可选 CA 文件，默认校验 TLS 证书')
        self.http_timeout = QLineEdit('10')
        choose = QPushButton('选择…')
        choose.clicked.connect(lambda: self._choose(self.upload))
        fields.addRow(row(self.method, self.url))
        fields.addRow('请求头', self.headers)
        fields.addRow('请求体', self.body)
        fields.addRow('上传', row(self.upload, choose))
        fields.addRow('证书', self.ca)
        fields.addRow('超时 (s)', self.http_timeout)
        request.body.addWidget(self.http_parameters, 1)
        self.http_button = primary(QPushButton('发送 HTTP 请求'), 'send')
        self.http_button.clicked.connect(self.send_http)
        self.http_cancel = QPushButton('取消读取')
        self.http_cancel.clicked.connect(self._cancel.set)
        request.body.addLayout(row(self.http_button, self.http_cancel))
        self.http_output = QPlainTextEdit()
        result = OutputPanel('响应', self.http_output, '发送请求后查看响应头与正文，HTTP 错误响应也会保留。')
        self.http_view = QComboBox()
        self.http_view.setAccessibleName('响应视图')
        self.http_view.addItems(['结果摘要', '正文原文', 'JSON 预览', '响应头', 'HEX 预览'])
        self.http_view.setEnabled(False)
        self.http_view.currentIndexChanged.connect(self._display_http)
        result.head.insertWidget(3, self.http_view)
        self.http_status = Badge('等待请求')
        self.http_time = Badge('耗时 —')
        self.http_size = Badge('大小 —')
        self._http_pending = False
        result.body.insertLayout(1, row(self.http_status, self.http_time, self.http_size, None))
        self.copy_http_button = QPushButton('复制原始结果')
        self.copy_http_button.setEnabled(False)
        self.copy_http_button.clicked.connect(self.copy_http)
        self.http_hint = hint('最多读取 1 MiB，正文最多显示 200000 字符。取消可能需等待当前读取超时。')
        result.body.addLayout(row(self.http_hint, self.copy_http_button))
        layout.addWidget(split(request, result, (10, 11)))
        self.tabs.addTab(page, 'HTTP')

    def _http_reset(self, status='等待请求', tone='muted'):
        self._last_http = None
        self.copy_http_button.setEnabled(False)
        self.http_view.setEnabled(False)
        self.http_hint.setText('最多读取 1 MiB，正文最多显示 200000 字符。取消可能需等待当前读取超时。')
        self.http_status.show_value(status, tone)
        self.http_time.show_value('耗时 —', 'muted')
        self.http_size.show_value('大小 —', 'muted')

    def _mqtt_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mqtt_parameters = Section('MQTT 连接', 'network', 'accent')
        fields = form()
        self.host = QLineEdit('127.0.0.1')
        self.mqtt_port = QLineEdit('1883')
        self.mqtt_port.setMaximumWidth(80)
        self.mqtt_port.setAccessibleName('MQTT 端口')
        self.client_id = QLineEdit()
        self.client_id.setPlaceholderText('可选')
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText('仅保存在内存中')
        self.tls = QCheckBox('TLS 验证服务器证书')
        self.mqtt_ca = QLineEdit()
        self.mqtt_ca.setPlaceholderText('可选 CA 文件')
        fields.addRow('主机', row(self.host, QLabel('端口'), self.mqtt_port))
        fields.addRow('Client ID', self.client_id)
        fields.addRow('用户名', self.username)
        fields.addRow('密码', self.password)
        fields.addRow(self.tls)
        fields.addRow('证书', self.mqtt_ca)
        self.mqtt_parameters.body.addLayout(fields)
        self.connect_button = primary(QPushButton('连接 MQTT'), 'link')
        self.connect_button.clicked.connect(self.toggle_mqtt)
        self.mqtt_state = hint('未连接，恢复工程不自动连接或发布')
        left = QWidget()
        controls = QVBoxLayout(left)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(self.mqtt_parameters)
        controls.addLayout(row(self.connect_button, self.mqtt_state))
        publish = Section('订阅与发布', 'tx', 'tx')
        self.topic = QLineEdit('device/status')
        self.topic.setPlaceholderText('主题')
        self.qos = QComboBox()
        self.qos.addItems(['0', '1', '2'])
        self.retain = QCheckBox('Retain')
        self.subscribe_button = QPushButton('订阅')
        self.subscribe_button.clicked.connect(self.subscribe)
        publish.body.addLayout(row(self.topic, self.subscribe_button))
        self.publish_body = highlight(QPlainTextEdit(), '待发布的消息正文')
        publish.body.addWidget(self.publish_body, 1)
        self.publish_button = QPushButton('发布一次')
        self.publish_button.clicked.connect(self.publish)
        publish.body.addLayout(row(QLabel('QoS'), self.qos, self.retain, None, self.publish_button))
        controls.addWidget(publish, 1)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText('检索主题或消息')
        self.filter.textChanged.connect(self._rebuild_messages)
        self.mqtt_output = QPlainTextEdit()
        self.mqtt_output.setMaximumBlockCount(self.messages.maxlen)
        stream = OutputPanel('接收消息', self.mqtt_output, '连接并订阅后，收到的消息会显示在这里。')
        self.message_count = Badge('0 条')
        self._matches_count = 0
        stream.head.insertWidget(3, self.message_count)
        stream.body.insertWidget(1, self.filter)
        stream.body.addWidget(hint('保留最近 500 条。每条最多接收 64 KiB，显示前 4096 字符。断线重连会恢复订阅，不重放发布。'))
        layout.addWidget(split(left, stream, (4, 6)))
        self.tabs.addTab(page, 'MQTT')
        self._controls()

    def _choose(self, field):
        path, _ = QFileDialog.getOpenFileName(self, '选择文件')
        if path: field.setText(path)

    def log(self, direction, text):
        writer = self.owner._writer
        if writer is not None:
            try: writer.push(direction, text)
            except RuntimeError: pass

    def send_http(self):
        if self._busy: return
        if self.owner._automation_active():
            self._http_reset('任务占用', 'warn')
            self.http_output.setPlainText('自动化任务进行中，请先结束任务')
            return
        try:
            headers = json.loads(self.headers.toPlainText())
            if not isinstance(headers, dict): raise ValueError('请求头须为 JSON 对象')
            options = dict(method=self.method.currentText(), url=self.url.text(), headers=headers, body=self.body.toPlainText(),
                           upload=self.upload.text() or None, timeout=float(self.http_timeout.text()), ca_file=self.ca.text() or None)
            self._http_pending = True
            self._http_reset('请求中', 'accent')
            self.http_output.setPlainText('请求中…')
            self.start_task(lambda: dict(kind='http', result=self.http_runner(**options, max_bytes=1024 ** 2, cancel=self._cancel, logger=self.log)))
        except (ValueError, TypeError) as exc:
            self._http_pending = False
            self._http_reset('参数错误', 'error')
            self.http_output.setPlainText(str(exc))

    def toggle_mqtt(self):
        if self._busy: return
        if self.owner._automation_active():self.mqtt_state.setText('自动化任务进行中，请先结束任务');return
        if self._session is not None:
            session, self._session = self._session, None
            self.start_task(lambda: (session.close(), dict(kind='disconnect'))[1]); return
        try:
            options = dict(host=self.host.text().strip(), port=int(self.mqtt_port.text()), client_id=self.client_id.text(), username=self.username.text(),
                           password=self.password.text(), tls=self.tls.isChecked(), ca_file=self.mqtt_ca.text(), on_message=self.message_arrived.emit,
                           on_state=self.state_arrived.emit, logger=self.log)
            session = self.mqtt_factory(**options)
            def action():
                session.connect(); return dict(kind='mqtt', resource=session)
            self.start_task(action)
        except (ValueError, TypeError) as exc:
            self.mqtt_state.setText(str(exc))
            set_tone(self.mqtt_state, 'error')

    def subscribe(self):
        if self._busy or self._session is None: return
        topic, qos, session = self.topic.text(), int(self.qos.currentText()), self._session
        self.start_task(lambda: dict(kind='mqtt_action', result=session.subscribe(topic, qos)))

    def publish(self):
        if self._busy or self._session is None: return
        topic, payload, qos, retain, session = self.topic.text(), self.publish_body.toPlainText(), int(self.qos.currentText()), self.retain.isChecked(), self._session
        self.start_task(lambda: dict(kind='mqtt_action', result=session.publish(topic, payload, qos, retain)))

    def on_result(self, result, error):
        was_http, self._http_pending = self._http_pending, False
        if error:
            if was_http:
                cancelled = self._cancel.is_set()
                self._http_reset('已取消' if cancelled else '请求失败', 'warn' if cancelled else 'error')
                self.http_output.setPlainText(error)
            else:
                self.mqtt_state.setText(error)
                set_tone(self.mqtt_state, 'error')
            return
        if result['kind'] == 'http':
            self._last_http = result['result']
            self.http_view.setEnabled(True)
            self.copy_http_button.setEnabled(True)
            self._display_http()
        elif result['kind'] == 'mqtt':
            self._session = result['resource']
            self._state('已连接')
        elif result['kind'] == 'disconnect':
            self._state('已断开')
        else:
            self.mqtt_state.setText(json.dumps(result.get('result'), ensure_ascii=False))
            set_tone(self.mqtt_state, 'accent')

    def _display_http(self):
        data = self._last_http
        if data is None:
            return
        code = data['status']
        self.http_status.show_value(f'HTTP {code}', 'ok' if 200 <= code < 300 else 'warn' if code < 400 else 'error')
        self.http_time.show_value(f"{data['elapsed_ms']:.1f} ms", 'violet')
        body = data['body'][:200000]
        view = self.http_view.currentText()
        clipped = len(body) < len(data['body'])
        note = '正文最多显示 200000 字符。“复制原始结果”包含已读取的全部内容。'
        if view == '响应头':
            text = json.dumps(data.get('headers', {}), ensure_ascii=False, indent=2)
            clipped = False
        elif view == '正文原文':
            text = body
        elif view == 'JSON 预览':
            note = '按 JSON 解析展示，核对原始数值、重复键或转义时请切到正文原文。'
            try:
                if clipped or data['truncated']:
                    raise ValueError('正文已截断，请查看正文原文。')
                value = json.loads(body)
                # Bound indentation expansion for untrusted, deeply nested responses.
                parts = []
                length = 0
                for part in json.JSONEncoder(ensure_ascii=False, indent=2, allow_nan=False).iterencode(value):
                    length += len(part)
                    if length > 200000:
                        raise ValueError('排版超过 200000 字符，请查看正文原文。')
                    parts.append(part)
                text = ''.join(parts)
            except (ValueError, RecursionError) as exc:
                text = f'无法预览 JSON\n{exc}'
        elif view == 'HEX 预览':
            note = '每行 16 字节，左侧为十六进制偏移。最多预览前 4096 字节。'
            raw = data.get('body_hex', '')[:4096 * 3].strip()
            text = '\n'.join(f'{i // 3:08X}  {raw[i:i + 47].upper()}' for i in range(0, len(raw), 48))
            clipped = data['bytes'] > 4096
        else:
            summary = {k: v for k, v in data.items() if k != 'body_hex'}
            summary['body'] = body
            text = json.dumps(summary, ensure_ascii=False, indent=2)
        suffix = ' · 读取截断' if data['truncated'] else ' · 显示截断' if clipped else ''
        self.http_size.show_value(f"{data['bytes']} B{suffix}", 'warn' if suffix else 'rx')
        self.http_hint.setText(note)
        self.http_output.setPlaceholderText('响应内容为空')
        self.http_output.setPlainText(text)

    def _controls(self):
        if not hasattr(self, 'connect_button'):
            return
        self.http_parameters.setEnabled(not self._busy); self.http_button.setEnabled(not self._busy); self.http_cancel.setEnabled(self._busy and self._http_pending)
        self.mqtt_parameters.setEnabled(not self._busy and self._session is None)
        self.connect_button.setEnabled(not self._busy); self.connect_button.setText('断开 MQTT' if self._session else '连接 MQTT')
        for button in (self.subscribe_button, self.publish_button): button.setEnabled(not self._busy and self._session is not None)

    def _state(self, state):
        if not self._closed:
            self.mqtt_state.setText(state)
            set_tone(self.mqtt_state, 'ok' if state == '已连接' or state.startswith('订阅确认') else 'warn')

    def _message(self, message):
        if self._closed: return
        # A matching message can age out even when the new message is filtered out.
        evicted = len(self.messages) == self.messages.maxlen and self._matches(self.messages[0])
        self.messages.append(message)
        if evicted and self.filter.text():
            cursor = self.mqtt_output.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            cursor.movePosition(cursor.MoveOperation.NextBlock, cursor.MoveMode.KeepAnchor)
            if cursor.hasSelection():
                cursor.removeSelectedText()
            else:
                self.mqtt_output.clear()
        if evicted:
            self._matches_count -= 1
        if self._matches(message):
            self.mqtt_output.appendPlainText(self._format_message(message))
            self._matches_count += 1
        self._update_count()

    def _update_count(self):
        count = f'{self._matches_count} / {len(self.messages)} 条' if self.filter.text() else f'{len(self.messages)} 条'
        self.message_count.show_value(count, 'rx' if self._matches_count else 'muted')

    def _matches(self, message): return self.filter.text().casefold() in (message['topic'] + ' ' + message['payload']).casefold()
    def _format_message(self, message): return json.dumps({**message, 'payload': message['payload'][:4096], 'hex': '(使用结果/日志查看原文)'}, ensure_ascii=False)
    def _rebuild_messages(self):
        lines = [self._format_message(message) for message in self.messages if self._matches(message)]
        self.mqtt_output.setPlainText('\n'.join(lines))
        self._matches_count = len(lines)
        self._update_count()

    def copy_http(self):
        if self._last_http is not None: QApplication.clipboard().setText(json.dumps(self._last_http, ensure_ascii=False, indent=2))

    def settings(self):
        try: headers = json.loads(self.headers.toPlainText())
        except ValueError: headers = {}
        headers = {key: value for key, value in headers.items() if not SENSITIVE.search(key)} if isinstance(headers, dict) else {}
        try: url = safe_url(self.url.text())
        except ValueError: url = ''
        return dict(http=dict(method=self.method.currentText(), url=url, headers=headers, body=safe_payload(self.body.toPlainText()), upload=self.upload.text(), ca=self.ca.text(), timeout=self.http_timeout.text()),
                    mqtt=dict(host=self.host.text(), port=self.mqtt_port.text(), client_id=self.client_id.text(), username=self.username.text(), tls=self.tls.isChecked(), ca=self.mqtt_ca.text(), topic=self.topic.text(), qos=self.qos.currentText(), retain=self.retain.isChecked()))

    def restore_settings(self, settings):
        if self.active: return
        settings = settings if isinstance(settings, dict) else {}; http = settings.get('http', {}); mqtt = settings.get('mqtt', {})
        http = http if isinstance(http, dict) else {}; mqtt = mqtt if isinstance(mqtt, dict) else {}
        self.method.setCurrentText(http.get('method') if self.method.findText(str(http.get('method'))) >= 0 else 'GET')
        for field, key, default in ((self.url, 'url', 'http://127.0.0.1:8000/'), (self.upload, 'upload', ''), (self.ca, 'ca', ''), (self.http_timeout, 'timeout', '10')): field.setText(str(http.get(key, default)))
        self.headers.setPlainText(json.dumps(http.get('headers', {}), ensure_ascii=False)); self.body.setPlainText(str(http.get('body', '')))
        for field, key, default in ((self.host, 'host', '127.0.0.1'), (self.mqtt_port, 'port', '1883'), (self.client_id, 'client_id', ''), (self.username, 'username', ''), (self.mqtt_ca, 'ca', ''), (self.topic, 'topic', 'device/status')): field.setText(str(mqtt.get(key, default)))
        self.password.clear(); self.publish_body.clear(); self.tls.setChecked(bool(mqtt.get('tls', False))); self.retain.setChecked(bool(mqtt.get('retain', False))); self.qos.setCurrentText(str(mqtt.get('qos', '0')) if str(mqtt.get('qos', '0')) in ('0','1','2') else '0')
        self.messages.clear()
        self.filter.clear()
        self._rebuild_messages()
        self.mqtt_state.setText('未连接，恢复工程不自动连接或发布')
        set_tone(self.mqtt_state, 'muted')
        self.http_output.clear()
        self._http_reset()
        self.http_view.setCurrentIndex(0)
        self.http_output.setPlaceholderText('发送请求后查看响应头与正文，HTTP 错误响应也会保留。')
        self._controls()

    def shutdown(self):
        super().shutdown()
        if self._session is not None: self._session.close(); self._session = None
