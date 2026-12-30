"""Live fault recorder with an independent read-only subscription to the main port."""
import codecs
from pathlib import Path
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout,
)

from aibox.core.fault_capture import FaultCapture, read_report
from aibox.core.serial_monitor import SerialBuffer
from aibox.ui.panels import row
from aibox.ui.task_page import TaskPage


class FaultPanel(TaskPage):
    saved = Signal(str, str)

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.trigger = QLineEdit('HardFault')
        self.trigger.setToolTip('额外捕获 ERROR 和 60 秒内的三次 BOOT')
        self.heartbeat = QLineEdit()
        self.heartbeat.setPlaceholderText('心跳词，留空关闭')
        self.before, self.after, self.silence = QSpinBox(), QSpinBox(), QSpinBox()
        for spin, default, minimum in ((self.before, 30, 0), (self.after, 10, 0), (self.silence, 30, 1)):
            spin.setRange(minimum, 600)
            spin.setValue(default)
            spin.setSuffix(' s')
        self.toggle = QPushButton('开始抓取')
        self.toggle.clicked.connect(self._toggle)
        self.open_report = QPushButton('查看报告')
        self.open_report.clicked.connect(self._show_report)
        self.state = QLabel('仅读取主串口。匹配错误、重复启动或心跳超时后保存现场。')
        self.state.setTextFormat(Qt.PlainText)
        self.state.setProperty('muted', True)
        self.saved.connect(self._saved)
        self._feed = self._buffer = None
        self._reason = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row(QLabel('故障词'), self.trigger, QLabel('前'), self.before,
                             QLabel('后'), self.after, self.heartbeat, QLabel('超时'), self.silence))
        layout.addLayout(row(self.toggle, self.open_report, self.state))

    def _saved(self, path, kind):
        self.state.setText(f'{kind} · {Path(path).name}')
        self.state.setToolTip(path)

    def _running(self, value):
        for field in (self.before, self.after, self.trigger, self.heartbeat, self.silence):
            field.setEnabled(not value)
        self.toggle.setEnabled(True)
        self.toggle.setText('停止抓取' if value else '开始抓取')

    def _toggle(self):
        if self.active:
            self.stop('stopped')
            return
        feed = self.owner._serial_feed
        if feed is None:
            self.state.setText('请先在数据收发页连接主串口')
            return
        try:
            recorder = FaultCapture(Path(self.owner._log_dir) / 'captures', trigger=self.trigger.text(),
                                    before=self.before.value(), after=self.after.value(),
                                    heartbeat=self.heartbeat.text(), silence=self.silence.value(),
                                    source=self.owner._connected_port, on_save=self.saved.emit)
        except ValueError as exc:
            self.state.setText(str(exc))
            return
        self._reason = 'stopped'
        self._feed, self._buffer = feed, SerialBuffer()
        start = time.monotonic()
        feed.attach(self._buffer)
        self._running(True)
        self.state.setText('等待触发 · ERROR 和重复 BOOT 同时生效')
        self.start_task(lambda: self._listen(feed, self._buffer, start, recorder))

    def _listen(self, feed, buffer, start, recorder):
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        try:
            while True:
                entries, lost, _, _ = buffer.drain()
                if lost != recorder.dropped_bytes:
                    decoder.reset()
                    recorder.gap(lost)
                for stamp, direction, data in entries:
                    text = decoder.decode(data) if direction == 'RX' else data.decode('utf8', errors='replace')
                    recorder.feed(stamp - start, direction, text)
                if entries:
                    continue
                if self._cancel.is_set():
                    recorder.finish(time.monotonic() - start, self._reason)
                    return len(recorder.paths), recorder.suppressed
                recorder.tick(time.monotonic() - start)
                self._cancel.wait(.05)
        finally:
            feed.detach(buffer)

    def stop(self, reason='disconnected'):
        if self.active:
            self._reason = reason
            self._feed.detach(self._buffer)
            self._cancel.set()
            self.toggle.setEnabled(False)

    def on_result(self, result, error):
        self._feed = self._buffer = None
        self._running(False)
        if error:
            self.state.setText('抓取失败 ' + error)
        else:
            count, skipped = result
            self.state.setText(f'抓取结束 · {count} 份报告' + (f' · 已达上限，略过 {skipped} 次' if skipped else ''))

    def _show_report(self):
        directory = Path(self.owner._log_dir) / 'captures'
        name, _ = QFileDialog.getOpenFileName(self, '打开故障现场', str(directory), '故障报告 (*.json)')
        if not name:
            return
        try:
            data = read_report(name)
            status = '完整' if data['complete'] and not data['truncated'] else '部分记录'
            status += ' · ' + str(data['reason'])
            lines = [f"{item['time_s']:.3f} s   {item['kind']}" for item in data['events']]
            lines += [f"{item['time_s'] - data['trigger_s']:+.3f}   {item['direction']}  {item['text']}"
                      for item in data['records']]
        except (ValueError, OSError, KeyError, TypeError, OverflowError) as exc:
            self.state.setText('无法打开报告 ' + str(exc))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('故障现场 · ' + status)
        dialog.resize(800, 540)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText('\n'.join(lines))
        layout.addWidget(text)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()
        dialog.deleteLater()
