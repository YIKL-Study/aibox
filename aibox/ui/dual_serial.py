"""Two UART views, each independent or following the main serial connection."""
import codecs
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from aibox.core.ports import list_ports
from aibox.core.runtime_info import same_serial_port
from aibox.core.serial_monitor import SerialBuffer
from aibox.ui.panels import Badge, ByteTotals, Section, highlight, hint, primary
from aibox.ui.workbench_visuals import ActionButton, set_button_icon
from aibox.core.sender import Sender
from aibox.core.serial_reader import SerialReader
from aibox.core.serial_tx import SerialWriteQueue, WRITE_TIMEOUT


class _Session(SerialBuffer):
    shared = False

    def __init__(self, port, baud):
        super().__init__()
        self.port = port
        self.baud = baud
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.error = ''
        self.close_error = ''
        self.notice = ''


class _Mirror(_Session):
    """Never holds a driver, sender or write queue."""
    shared = True

    def __init__(self, owner):
        super().__init__(owner._connected_port, owner._connected_baud)
        self.follow(owner)

    def follow(self, owner):
        self.port = owner._connected_port
        frame = owner._connected_framing
        self.format = f"{frame['databits']}{frame['parity']}{frame['stopbits']:g}"
        self.feed = owner._serial_feed
        self.feed.attach(self)
        self.ready.set()

    def pause(self):
        self.feed.detach(self)
        self.ready.clear()

    def close(self, notice='已解除共享，数据收发仍保持连接'):
        self.feed.detach(self)
        self.notice = notice
        self.stopping.set()
        self.finished.set()


class _Connection(_Session):
    """Open and close driver handles outside the Qt thread."""

    def __init__(self, port, baud, opener):
        super().__init__(port, baud)
        self._tx = None
        threading.Thread(target=self._run, args=(opener,), daemon=True).start()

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
            reader = SerialReader(port, on_data=lambda data: self.record('RX', data),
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
                self.close_error = str(exc) or type(exc).__name__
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
                self.record('TX', data, started)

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
        self._independent_baud = None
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
        self.port.currentTextChanged.connect(self.preview)
        self.controls()

    def preview(self):
        if self.session is not None:
            return
        shared = self.page.can_share(self.port.currentText())
        self.open_button.setText('共享查看' if shared else '打开')
        self.baud.setEnabled(not shared)
        self.baud.setToolTip('共享时沿用数据收发的串口参数' if shared else '')

    def set_ports(self, ports):
        current = self.port.currentText()
        self.port.clear()
        self.port.addItems(ports)
        self.port.setEditText(current)

    def settings(self):
        return dict(port=self.port.currentText(), baud=self._independent_baud or self.baud.value(), mode=self.mode.currentText(),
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
        shared = self.page.can_share(port)
        conflict = '' if shared else self.page.conflict(port)
        if conflict:
            self.status.setText(conflict)
            return
        self.dropped = 0
        self.decoder.reset()
        self.totals.update_counts(0, 0)
        if shared:
            self.session = _Mirror(self.page.owner)
            self._independent_baud = self.baud.value()
            self.baud.setValue(self.session.baud)
        else:
            self.session = _Connection(port, self.baud.value(), self.page.owner._open_port_fn)
        self.controls()

    def send(self):
        if self.session is None or self.session.shared or not self.input.text():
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
            if self._independent_baud is not None:
                self.baud.setValue(self._independent_baud)
                self._independent_baud = None
            self.controls()
            self.status.setText(session.error or session.notice or '已关闭')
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
        shared = bool(session and session.shared)
        self.port.setEnabled(session is None)
        self.baud.setEnabled(session is None)
        self.open_button.setText('解除共享' if shared else '关闭')
        self.open_button.setEnabled(session is None or not session.stopping.is_set())
        self.input.setEnabled(not shared)
        self.ending.setEnabled(not shared)
        self.input.setPlaceholderText('只读共享，请在数据收发中发送' if shared else '发送到此串口')
        self.send_button.setEnabled(bool(session and not shared and session.ready.is_set() and not session.stopping.is_set()))
        if session is None:
            self.state.show_value('未连接', 'muted')
            self.preview()
        elif session.close_error:
            self.state.show_value('异常', 'error')
            self.status.setText('关闭异常：' + session.close_error)
        elif session.stopping.is_set():
            self.state.show_value('关闭中', 'warn')
            self.status.setText(session.error or session.notice or '正在释放串口…')
        elif shared and not session.ready.is_set():
            self.state.show_value('等待重连', 'warn')
            self.status.setText('数据收发断开，重连后继续只读共享')
        elif shared:
            self.state.show_value('共享只读', 'accent')
            self.status.setText(f'数据收发 · {session.port} @ {session.baud} · {session.format} · 只读')
        elif not session.ready.is_set():
            self.state.show_value('打开中', 'accent')
            self.status.setText('正在打开串口…')
        else:
            self.state.show_value('已连接', 'ok')
            self.status.setText('%s @ %d' % (session.port, session.baud))
        self.page.changed()


class DualSerialPage(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.started = time.monotonic()
        self._enumerated = False
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        description = QLabel('选择数据收发已打开的端口可只读共享。独立串口使用 8N1，两栏时间单位为秒。')
        description.setWordWrap(True)
        top.addWidget(description, 1)
        if hasattr(owner, 'show_serial_owners'):
            owners = QPushButton('串口占用')
            set_button_icon(owners, 'serial')
            owners.clicked.connect(owner.show_serial_owners)
            top.addWidget(owners)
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
        layout.addWidget(panes, 1)
        self.notice = QLabel()
        self.notice.hide()
        layout.addWidget(self.notice)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    @property
    def active(self):
        return any(pane.session is not None for pane in self.lanes.values())

    def owns(self, port):
        return any(pane.session and not pane.session.shared and same_serial_port(pane.session.port, port)
                   for pane in self.lanes.values())

    def snapshot(self):
        rows = []
        for key, pane in self.lanes.items():
            session = pane.session
            if session is None or (session.shared and session.stopping.is_set()):
                continue
            state = ('close_failed' if session.close_error else 'closing' if session.stopping.is_set()
                     else 'connected' if session.ready.is_set() else 'opening')
            rows.append(dict(owner='dual_' + key, port=session.port, baud=session.baud,
                             shared=session.shared, state=state))
        return rows

    def changed(self):
        if getattr(self.owner, 'dual_serial_page', None) is self:
            self.owner._publish_serial_state()

    def can_share(self, port):
        return (getattr(self.owner, '_serial_feed', None) is not None
                and same_serial_port(self.owner._connected_port, port))

    def main_started(self):
        port = self.owner._connected_port
        for pane in self.lanes.values():
            if pane.port.findText(port) < 0:
                current = pane.port.currentText()
                pane.port.insertItem(0, port)
                pane.port.setEditText(current)
            session = pane.session
            if session and session.shared and not session.stopping.is_set():
                pane.port.setEditText(port)
                pane.decoder.reset()
                session.follow(self.owner)
                pane.log.appendPlainText(f'已重连 {port}')
                pane.controls()
            pane.preview()

    def main_stopped(self, *, waiting=False):
        for pane in self.lanes.values():
            if pane.session and pane.session.shared and not pane.session.stopping.is_set():
                if waiting:
                    pane.session.pause()
                else:
                    pane.session.close('数据收发已断开，共享结束')
            pane.preview()

    def conflict(self, port):
        if hasattr(self.owner, 'serial_conflict'):
            return self.owner.serial_conflict(port)
        return '这个串口已在 aibox 中打开。' if self.owns(port) else ''

    def refresh_ports(self):
        try:
            ports = list_ports()
            primary = getattr(self.owner, '_connected_port', None)
            if primary and primary not in ports:
                ports = [primary, *ports]
        except Exception as exc:
            self.notice.setText('枚举串口失败：' + str(exc))
            self.notice.show()
            return
        for pane in self.lanes.values():
            pane.set_ports(ports)
        self.notice.clear()
        self.notice.hide()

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
