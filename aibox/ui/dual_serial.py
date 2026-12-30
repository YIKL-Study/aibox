"""Side-by-side UART sessions with a shared clock and independent TX/RX."""
import codecs
from collections import deque
import os
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from aibox.core.ports import list_ports
from aibox.ui.panels import Badge, ByteTotals, Section, highlight, hint, primary
from aibox.ui.workbench_visuals import ActionButton, set_button_icon
from aibox.core.sender import Sender
from aibox.core.serial_reader import SerialReader
from aibox.core.serial_tx import SerialWriteQueue, WRITE_TIMEOUT


def port_key(port):
    if os.name == 'nt':
        return port.removeprefix('\\\\.\\').casefold()
    return os.path.realpath(port)


class _Connection:
    """Open and close driver handles outside the Qt thread."""
    def __init__(self, port, baud, opener):
        self.port = port
        self.baud = baud
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.error = ''
        self.close_error = ''
        self._pending = deque(maxlen=128)
        self._lock = threading.Lock()
        self._dropped = 0
        self._bytes = {'RX': 0, 'TX': 0}
        self._tx = None
        threading.Thread(target=self._run, args=(opener,), daemon=True).start()

    def _record(self, direction, data, timestamp=None):
        entry = (time.monotonic() if timestamp is None else timestamp, direction, bytes(data))
        with self._lock:
            self._bytes[direction] += len(data)
            if len(self._pending) == self._pending.maxlen:
                self._dropped += len(self._pending[0][2])
            self._pending.append(entry)

    def drain(self):
        with self._lock:
            entries = [self._pending.popleft() for _ in range(min(32, len(self._pending)))]
            return entries, self._dropped, self._bytes['RX'], self._bytes['TX']

    def close(self, error=''):
        if error and not self.error:
            self.error = error
        self.stopping.set()

    def _run(self, opener):
        port = reader = None
        try:
            port = opener(self.port, self.baud, write_timeout=WRITE_TIMEOUT)
            if self.stopping.is_set():
                return
            sender = Sender(port)
            self._tx = SerialWriteQueue(sender)
            reader = SerialReader(port, on_data=lambda data: self._record('RX', data),
                                  on_disconnect=lambda: self.close('串口连接断开'))
            reader.start()
            self.ready.set()
            self.stopping.wait()
        except Exception as exc:
            self.close(str(exc))
        finally:
            if self._tx is not None:
                self._tx.close()
            try:
                if reader is not None:
                    reader.request_stop()
                    for name in ('cancel_write', 'cancel_read'):
                        cancel = getattr(port, name, None)
                        if cancel is not None:
                            try:
                                cancel()
                            except Exception:
                                pass
                    reader.stop(raise_on_close=True)
                elif port is not None:
                    port.close()
            except Exception as exc:
                self.close_error = str(exc)
            self.finished.set()

    def send(self, data):
        if not self.ready.is_set() or self.stopping.is_set():
            raise RuntimeError('串口还未就绪')
        tx = self._tx

        def write():
            started = time.monotonic()
            tx.sender.send_bytes(data)
            return started

        def complete(result):
            try:
                started = result.result()
            except Exception as exc:
                if not self.stopping.is_set():
                    self.close(str(exc))
            else:
                self._record('TX', data, started)

        tx.submit(write).add_done_callback(complete)


class SerialLane(Section):
    def __init__(self, title, page):
        super().__init__(title, 'serial', 'accent' if title.endswith('A') else 'violet')
        self.totals = ByteTotals()
        self.state = Badge('未连接')
        self.head.addWidget(self.totals)
        self.head.addWidget(self.state)
        self.page = page
        self.session = None
        self._control_state = None
        self.dropped = 0
        self.decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        layout = self.body
        connection = QHBoxLayout()
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.port.lineEdit().setPlaceholderText('COM / tty')
        self.baud = QSpinBox()
        self.baud.setRange(1, 10000000)
        self.baud.setValue(115200)
        self.open_button = QPushButton('打开')
        set_button_icon(self.open_button, 'link')
        self.open_button.clicked.connect(self.toggle)
        connection.addWidget(self.port, 1)
        connection.addWidget(self.baud)
        connection.addWidget(self.open_button)
        layout.addLayout(connection)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2500)
        self.highlight = highlight(self.log, '打开串口后，收发时间以秒为单位显示。')
        layout.addWidget(self.log, 1)
        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setMaxLength(4096)
        self.input.setPlaceholderText('发送到此串口')
        self.input.returnPressed.connect(self.send)
        self.mode = QComboBox()
        self.mode.addItems(['文本', 'HEX'])
        self.mode.currentIndexChanged.connect(lambda: self.decoder.reset())
        self.ending = QComboBox()
        for name, value in (('不加行尾', b''), ('CRLF', b'\r\n'), ('LF', b'\n')):
            self.ending.addItem(name, value)
        self.send_button = ActionButton('发送', 'send')
        self.send_button.clicked.connect(self.send)
        row.addWidget(self.input, 1)
        row.addWidget(self.mode)
        row.addWidget(self.ending)
        row.addWidget(self.send_button)
        layout.addLayout(row)
        self.status = hint('')
        layout.addWidget(self.status)
        self.controls()

    def set_ports(self, ports):
        current = self.port.currentText()
        self.port.clear()
        self.port.addItems(ports)
        self.port.setEditText(current)

    def settings(self):
        return dict(port=self.port.currentText(), baud=self.baud.value(), mode=self.mode.currentText(),
                    ending=self.ending.currentText())

    def restore(self, state):
        state = state if isinstance(state, dict) else {}
        self.port.setEditText(str(state.get('port', '')))
        baud = state.get('baud', 115200)
        self.baud.setValue(baud if type(baud) is int and 0 < baud <= 10000000 else 115200)
        self.mode.setCurrentIndex(max(0, self.mode.findText(str(state.get('mode', '文本')))))
        self.ending.setCurrentIndex(max(0, self.ending.findText(str(state.get('ending', '不加行尾')))))
        self.decoder.reset()
        self.log.clear()
        self.totals.update_counts(0, 0)
        self.state.show_value('未连接', 'muted')
        self.status.clear()

    def toggle(self):
        if self.session is not None:
            self.session.close()
            self.controls()
            return
        port = self.port.currentText().strip()
        if not port:
            self.status.setText('请选择一个串口。')
            return
        if self.page.port_busy(port):
            self.status.setText('这个串口已在 aibox 中打开。')
            return
        self.dropped = 0
        self.decoder.reset()
        self.totals.update_counts(0, 0)
        self.session = _Connection(port, self.baud.value(), self.page.owner._open_port_fn)
        self.controls()

    def send(self):
        if self.session is None or not self.input.text():
            return
        try:
            text = self.input.text()
            data = Sender._parse_hex(text) if self.mode.currentIndex() else text.encode('utf-8')
            if data:
                self.session.send(data + bytes(self.ending.currentData()))
                self.status.setText('%s @ %d' % (self.session.port, self.session.baud))
        except (ValueError, RuntimeError) as exc:
            self.status.setText(str(exc))

    def tick(self):
        session = self.session
        if session is None:
            return
        rows, dropped, rx, tx = session.drain()
        self.totals.update_counts(rx, tx)
        visible = []
        if dropped != self.dropped:
            self.decoder.reset()
            visible.append('显示缓冲积压，累计跳过 %d 字节' % dropped)
            self.dropped = dropped
        for timestamp, direction, raw in rows:
            if self.mode.currentIndex():
                body = raw.hex(' ').upper()
            else:
                body = (self.decoder.decode(raw) if direction == 'RX'
                        else raw.decode('utf-8', errors='replace'))
            if body:
                visible.append('%10.3f  %s  %s' % (timestamp - self.page.started, direction, body.rstrip('\r\n')))
        if visible:
            bar = self.log.verticalScrollBar()
            previous = bar.value()
            follow = previous == bar.maximum()
            self.log.appendPlainText('\n'.join(visible))
            if not follow:
                bar.setValue(previous)
        if session.finished.is_set() and not rows and not session.close_error:
            self.session = None
            self.controls()
            self.status.setText(session.error or '已关闭')
            if session.error:
                self.state.show_value('异常', 'error')
        else:
            self.controls()

    def controls(self):
        session = self.session
        if session is None:
            state = (None, False, False, '', '')
        else:
            state = (session, session.ready.is_set(), session.stopping.is_set(), session.error, session.close_error)
        if state == self._control_state:
            return
        self._control_state = state
        self.port.setEnabled(session is None)
        self.baud.setEnabled(session is None)
        self.open_button.setText('关闭' if session is not None else '打开')
        self.open_button.setEnabled(session is None or not session.stopping.is_set())
        self.send_button.setEnabled(bool(session and session.ready.is_set() and not session.stopping.is_set()))
        if session is None:
            self.state.show_value('未连接', 'muted')
        elif session.close_error:
            self.state.show_value('异常', 'error')
            self.status.setText('关闭异常：' + session.close_error)
        elif session.stopping.is_set():
            self.state.show_value('关闭中', 'warn')
            self.status.setText(session.error or '正在释放串口…')
        elif not session.ready.is_set():
            self.state.show_value('打开中', 'accent')
            self.status.setText('正在打开串口…')
        else:
            self.state.show_value('已连接', 'ok')
            self.status.setText('%s @ %d' % (session.port, session.baud))


class DualSerialPage(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.started = time.monotonic()
        self._enumerated = False
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel('两路使用同一计时起点，左列单位为秒。串口参数为 8N1。'), 1)
        refresh = primary(QPushButton('刷新串口'), 'refresh')
        refresh.clicked.connect(self.refresh_ports)
        top.addWidget(refresh)
        layout.addLayout(top)
        panes = QSplitter(Qt.Orientation.Horizontal)
        panes.setChildrenCollapsible(False)
        panes.setHandleWidth(8)
        self.lanes = {'a': SerialLane('串口 A', self), 'b': SerialLane('串口 B', self)}
        for pane in self.lanes.values():
            panes.addWidget(pane)
        layout.addWidget(panes)
        self.notice = QLabel()
        layout.addWidget(self.notice)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    @property
    def active(self):
        return any(pane.session is not None for pane in self.lanes.values())

    def owns(self, port):
        return any(pane.session and port_key(pane.session.port) == port_key(port) for pane in self.lanes.values())

    def port_busy(self, port):
        channel = getattr(self.owner, '_protocol_serial_channel', '')
        primary = channel.rsplit('/', 1)[0] if channel else ''
        return self.owns(port) or bool(primary and (
            self.owner._reader is not None or self.owner._serial_closing is not None
        ) and port_key(primary) == port_key(port))

    def refresh_ports(self):
        try:
            ports = list_ports()
        except Exception as exc:
            self.notice.setText('枚举串口失败：' + str(exc))
            return
        for pane in self.lanes.values():
            pane.set_ports(ports)
        self.notice.clear()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._enumerated:
            self._enumerated = True
            self.refresh_ports()

    def tick(self):
        for pane in self.lanes.values():
            pane.tick()

    def settings(self):
        return {key: pane.settings() for key, pane in self.lanes.items()}

    def restore_settings(self, values):
        values = values if isinstance(values, dict) else {}
        self.started = time.monotonic()
        for key, pane in self.lanes.items():
            pane.restore(values.get(key, {}))

    def shutdown(self):
        self.timer.stop()
        for pane in self.lanes.values():
            if pane.session:
                pane.session.close()
