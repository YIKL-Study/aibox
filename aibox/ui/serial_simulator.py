"""A local serial lab. Real serial state is never changed by this page."""
from copy import deepcopy
from pathlib import Path
import weakref

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from aibox.core import serial_simulator as sim
from aibox.core.automation import TaskRunner, load_task
from aibox.core.resources import write_outputs
from aibox.ui.task_page import TaskPage
from aibox.ui.dashboard import label, link
from aibox.ui.data_highlight import DataHighlighter
from aibox.ui.table_visuals import DataCellDelegate, STATE_TONES, TIMING_ROLE, TONE_ROLE
from aibox.ui.theme import set_tone
from aibox.ui.workbench_visuals import ActionButton, set_button_icon

_STATES = {'passed': '通过', 'failed': '失败', 'cancelled': '已取消', 'step_start': '运行中'}


def _behavior(row, data):
    if 'disconnect_ms' in row:
        return '断线', 'error'
    if not data:
        return '超时', 'warn'
    if any(line.strip() == b'ERROR' or line.startswith((b'+CME ERROR:', b'+CMS ERROR:'))
           for line in data.splitlines()):
        return '错误回包', 'error'
    return ('回包', 'ok') if row['tx'] else ('主动上报', 'violet')


def demo():
    def pair(command, *parts):
        return dict(tx=(command + '\r\n').encode().hex(' '),
                    rx=[dict(at_ms=ms, data=text.encode().hex(' ')) for ms, text in parts])
    return sim.scenario('AT 模块 · 版本与故障', [
        pair('AT', (20, 'O'), (50, 'K\r\n')),
        pair('AT+VER?', (80, 'v1.0\r\n')),
        pair('AT+X', (10, 'ERROR\r\n')),
        pair('AT+SLEEP'),
        dict(pair('AT+RST'), disconnect_ms=50),
    ])


def _display(raw):
    text = raw[:96].decode('utf8', errors='replace')
    text = text.replace('\r', r'\r').replace('\n', r'\n')
    if not text.isprintable() or '�' in text:
        text = raw[:96].hex(' ').upper()
    return text + (' …' if len(raw) > 96 else '')


class PairEditor(QDialog):
    def __init__(self, parent, row=None):
        super().__init__(parent)
        new = row is None
        row = row or dict(tx='', rx=[])
        self.setWindowTitle('编辑虚拟设备交互')
        self.resize(520, 345)
        layout = QFormLayout(self)
        self.tx = QPlainTextEdit(row['tx'])
        self.tx.setMaximumHeight(66)
        self.tx.setPlaceholderText('HEX，例如 41 54 0D 0A。留空表示设备主动上报')
        self.mode = QComboBox()
        self.mode.addItems(['正常或错误回包', '无响应（超时）', '断线（可先回包）'])
        self.rx = QPlainTextEdit('\n'.join(f"{b['at_ms']}  {b['data']}" for b in row['rx']))
        self.rx.setPlaceholderText('20  4F\n50  4B 0D 0A')
        self.when = QSpinBox()
        self.when.setRange(0, 60000)
        self.when.setSuffix(' ms')
        self.when.setValue(row.get('disconnect_ms', 100))
        layout.addRow('请求 HEX', self.tx)
        layout.addRow('设备行为', self.mode)
        layout.addRow(QLabel('每行一个分包，先写相对请求的毫秒数，再写 HEX。例如 50  4F 4B 0D 0A'))
        layout.addRow('回包', self.rx)
        layout.addRow('断开时间', self.when)
        self.error = label('', tone='error')
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.PlainText)
        layout.addRow(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.mode.currentIndexChanged.connect(self._mode)
        self.mode.setCurrentIndex(2 if 'disconnect_ms' in row else 0 if new or row['rx'] else 1)
        self._mode()

    def _mode(self):
        self.rx.setEnabled(self.mode.currentIndex() != 1)
        self.when.setEnabled(self.mode.currentIndex() == 2)

    def accept(self):
        try:
            row = dict(tx=bytes.fromhex(self.tx.toPlainText()).hex(' '), rx=[])
            if self.mode.currentIndex() != 1:
                for line in self.rx.toPlainText().splitlines():
                    if line.strip():
                        stamp, packet = line.split(maxsplit=1)
                        row['rx'].append(dict(at_ms=int(stamp), data=bytes.fromhex(packet).hex(' ')))
            if self.mode.currentIndex() == 2:
                row['disconnect_ms'] = self.when.value()
            elif self.mode.currentIndex() == 0 and not row['rx']:
                raise ValueError('至少填写一个分包，或选择无响应')
            sim.scenario('preview', [row])
        except ValueError as exc:
            self.error.setText(f'请检查时间与 HEX 字节。{exc}')
            return
        self.row = row
        super().accept()


class CaptureRange(QDialog):
    def __init__(self, parent, records):
        super().__init__(parent)
        self.setWindowTitle('选择录制范围')
        self.resize(430, 190)
        self.records = records
        form = QFormLayout(self)
        self.channel = QComboBox()
        self.channel.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.channel.addItems(sim.channels(records))
        self.first, self.last = QSpinBox(), QSpinBox()
        form.addRow('串口通道', self.channel)
        form.addRow('从第几轮', self.first)
        form.addRow('至第几轮（含）', self.last)
        form.addRow(QLabel('每次 TX 开始一轮，首条 TX 前的 RX 单独作为主动上报。'))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.channel.currentIndexChanged.connect(self._range)
        self.first.valueChanged.connect(self.last.setMinimum)
        self._range()

    def _range(self):
        channel = self.channel.currentText()
        directions = [r['direction'] for r in self.records
                      if r['source'] == 'serial' and r['channel'] == channel and r['data']]
        total = directions.count('TX') + int(directions[:1] == ['RX'])
        self.first.setRange(1, max(1, total))
        self.first.setValue(1)
        self.last.setRange(1, max(1, total))
        self.last.setValue(min(sim.MAX_EXCHANGES, total))


class SerialSimulatorPage(TaskPage):
    step_state = Signal(str, str)

    def __init__(self, owner):
        super().__init__()
        self.owner = weakref.proxy(owner)
        self._controls = []
        self._step_rows = {}
        self.last_result = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        intro = QHBoxLayout()
        intro.addWidget(label('离线模拟', pill=True, tone='violet'))
        self.hint = label('不占用真实串口。双击交互行可修改回包、延迟和故障。', muted=True)
        self.hint.setWordWrap(True)
        intro.addWidget(self.hint, 1)
        self.scene_metrics = label('', tone='rx')
        intro.addWidget(self.scene_metrics)
        layout.addLayout(intro)
        header = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setMaxLength(128)
        self.name.textEdited.connect(self._mark_modified)
        header.addWidget(self.name, 1)
        self._controls.append(self.name)
        layout.addLayout(header)

        def button(bar, title, callback, glyph=None, primary=False):
            if primary:
                item = ActionButton(title, glyph)
            else:
                item = QPushButton(title)
                if glyph:
                    set_button_icon(item, glyph)
            item.clicked.connect(lambda: self._guard(callback))
            bar.addWidget(item)
            self._controls.append(item)
            return item

        button(header, '新建', self.new_scene, 'plus')
        button(header, '示例', lambda: self._replace_scene(demo()))
        button(header, '导入录制…', self.import_recording)
        button(header, '取当前录制', lambda: self.select_capture(self.owner.protocol_page.capture.snapshot()))
        button(header, '打开场景…', self.open_scene, 'folder')
        button(header, '另存场景…', self.save_scene, 'file')
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['请求 TX', '响应 RX', '分包时序', '设备行为', '任务验证'])
        self.table.setItemDelegate(DataCellDelegate(self.table, badges=(3, 4), mono=(0, 1)))
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        headings = self.table.horizontalHeader()
        headings.setSectionResizeMode(QHeaderView.Stretch)
        for col in (3, 4):
            headings.setSectionResizeMode(col, QHeaderView.Fixed)
            self.table.setColumnWidth(col, 110)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.cellDoubleClicked.connect(lambda *_: self._guard(self.edit_row))
        layout.addWidget(self.table, 3)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        button(actions, '新增', lambda: self.edit_row(True), 'plus')
        button(actions, '编辑', self.edit_row, 'edit')
        button(actions, '移除', self.remove_row, 'clear')
        actions.addStretch()
        button(actions, '生成任务…', self.save_task)
        button(actions, '验证已有任务…', self.test_file)
        self.run_button = button(actions, '运行全部', self.run_all, 'play', primary=True)
        self.run_button.setToolTip('以当前场景的响应作为预期。独立断言请用“验证已有任务”。')

        box = QFrame()
        box.setObjectName('labPanel')
        bar = QHBoxLayout(box)
        bar.setContentsMargins(11, 9, 11, 9)
        bar.addWidget(label('手动试发', heading=True))
        self.position = label('', tone='accent', pill=True)
        self.mode = QComboBox()
        self.mode.addItems(['文本', 'HEX'])
        self.input = QLineEdit()
        self.input.setMaxLength(65536 * 3)
        self.input.setPlaceholderText('主动上报时保持为空')
        self.input.returnPressed.connect(lambda: self._guard(self.send))
        self.crlf = QCheckBox('CRLF')
        self.timeout = QDoubleSpinBox()
        self.timeout.setRange(.05, 60)
        self.timeout.setValue(3)
        self.timeout.setSuffix(' 秒')
        self.timeout.setToolTip('等待回包的超时时间')
        bar.addWidget(self.position)
        for field in (self.mode, self.input, self.crlf, self.timeout):
            bar.addWidget(field, 1 if field is self.input else 0)
            self._controls.append(field)
        self.send_button = button(bar, '试发', self.send, 'send', primary=True)
        button(bar, '重置', self.reset, 'refresh')
        self.stop_button = QPushButton('停止')
        self.stop_button.clicked.connect(self._cancel.set)
        bar.addWidget(self.stop_button)
        layout.addWidget(box)

        summary = QHBoxLayout()
        summary.addWidget(label('运行日志', heading=True))
        self.result_badge = label('', pill=True, tone='muted')
        summary.addWidget(self.result_badge)
        self.result_info = label('', muted=True)
        self.result_info.setWordWrap(True)
        summary.addWidget(self.result_info, 1)
        self.report_button = link('复制报告路径', self._copy_report, 'file')
        summary.addWidget(self.report_button)
        layout.addLayout(summary)
        self.output = QPlainTextEdit()
        self.output.setObjectName('simulationLog')
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(500)
        self.highlight = DataHighlighter(self.output)
        layout.addWidget(self.output, 2)
        self.progress.connect(self.output.appendPlainText)
        self.step_state.connect(self._step_changed)
        self.activity_changed.connect(self._busy_changed)
        self.set_scene(demo())

    def _summary(self, status, tone, info=''):
        self.result_badge.setText(status)
        set_tone(self.result_badge, tone)
        self.result_info.setText(info)
        self.report_button.setVisible(bool(self.last_result and self.last_result.get('report')))

    def _copy_report(self):
        if self.last_result and self.last_result.get('report'):
            QApplication.clipboard().setText(str(self.last_result['report']))
            self.owner.statusBar().showMessage('已复制本次模拟的报告路径', 3000)

    def _step_changed(self, step_id, state):
        if self._closed or step_id not in self._step_rows:
            return
        row = self._step_rows[step_id]
        item = self.table.item(row, 4)
        item.setText(_STATES[state])
        item.setData(TONE_ROLE, STATE_TONES[state])
        if state == 'step_start':
            self.table.selectRow(row)
            self._summary('运行中', 'accent', f'正在验证第 {row + 1} 轮 · {step_id}')

    def _clear_results(self):
        for index in range(self.table.rowCount()):
            self.table.item(index, 4).setText('待验证')
            self.table.item(index, 4).setData(TONE_ROLE, 'muted')

    def _guard(self, action):
        if self.active or self._closed:
            return
        try:
            action()
        except (OSError, ValueError, TypeError, RecursionError, OverflowError) as exc:
            self.output.appendPlainText(str(exc))

    def _busy_changed(self):
        for widget in self._controls:
            widget.setEnabled(not self.active)
        self.stop_button.setEnabled(self.active)
        self.send_button.setEnabled(not self.active and self.device.connected and
                                    self.device.index < len(self.device.rows))

    def _mark_modified(self):
        self._modified = True
        self.name.setToolTip('场景已编辑，切换工程或关闭窗口前请另存场景。')

    def _replace_scene(self, value):
        if self._modified and QMessageBox.question(
                self, '替换当前场景', '当前场景的修改还未另存。放弃修改并继续吗？',
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return False
        self.set_scene(value)
        return True

    def new_scene(self):
        dialog = PairEditor(self)
        if dialog.exec() and self._replace_scene(sim.scenario('新场景', [dialog.row])):
            self._mark_modified()
            self.name.selectAll()
            self.name.setFocus()

    def set_scene(self, value):
        if self.active:
            raise ValueError('请先停止当前模拟')
        self.device = sim.VirtualSerial(value)
        self.name.setText(value['name'])
        self.name.setToolTip('场景名称')
        self._modified = False
        self.table.setRowCount(len(self.device.rows))
        maximum = max((row.get('disconnect_ms', row['rx'][-1]['at_ms'] if row['rx'] else 0)
                       for row in self.device.rows), default=0)
        chunks = sum(len(row['rx']) for row in self.device.rows)
        self.scene_metrics.setText(f"{len(self.device.rows)} 轮交互   ·   {chunks} 个分包   ·   最长时序 {maximum} ms")
        for index, row in enumerate(self.device.rows):
            tx = bytes.fromhex(row['tx'])
            rx = b''.join(bytes.fromhex(b['data']) for b in row['rx'])
            event, tone = _behavior(row, rx)
            marks = [b['at_ms'] for b in row['rx']]
            end = row.get('disconnect_ms', marks[-1] if marks else None)
            timing = f"{len(marks)} 包 · {end} ms" if end is not None else '无响应'
            cells = ((_display(tx) or '主动上报', 'tx'), (_display(rx) or '—', 'rx' if rx else 'muted'),
                     (timing, 'error' if 'disconnect_ms' in row else 'rx'), (event, tone), ('待验证', 'muted'))
            for col, (text, color) in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setData(TONE_ROLE, color)
                if col == 2:
                    cell.setData(TIMING_ROLE, (end, maximum, marks))
                    times = '、'.join(str(ms) for ms in marks[:32])
                    if len(marks) > 32:
                        times += '…'
                    tip = '分包时间（ms） ' + times if marks else '无回包'
                    if 'disconnect_ms' in row:
                        tip += f"   ·   {end} ms 断线"
                    cell.setToolTip(tip)
                elif col in (0, 1):
                    data = tx if col == 0 else rx
                    cell.setToolTip(f"{len(data)} B   {data[:96].hex(' ').upper()}" + (' …' if len(data) > 96 else ''))
                self.table.setItem(index, col, cell)
        self.reset()

    def clear_scene(self):
        if not self.active:
            self.set_scene(demo())

    def reset(self):
        self.last_result = None
        self.device.reset()
        self._clear_results()
        self._summary('已就绪', 'ok')
        self.output.setPlainText('已就绪。试发按顺序核对请求。运行全部按当前场景预期执行，独立断言请用“验证已有任务”。')
        self._next()

    def _next(self):
        device = self.device
        if not device.connected or device.index == len(device.rows):
            self.position.setText('已断开' if not device.connected else '已结束')
            self.input.clear()
        else:
            self.position.setText(f'第 {device.index + 1}/{len(device.rows)} 轮')
            self.table.selectRow(device.index)
            data = bytes.fromhex(device.rows[device.index]['tx'])
            text = data.removesuffix(b'\r\n').decode('utf8', errors='replace')
            plain = text.isprintable() and '�' not in text
            self.mode.setCurrentIndex(0 if plain else 1)
            self.crlf.setChecked(plain and data.endswith(b'\r\n'))
            self.input.setText(text if plain else data.hex(' ').upper())
        self._busy_changed()

    def scene(self):
        return sim.scenario(self.name.text(), deepcopy(self.device.rows))

    def edit_row(self, new=False):
        rows = deepcopy(self.device.rows)
        # A disconnect must stay last, including when editing the built-in example.
        i = len(rows) - int('disconnect_ms' in rows[-1]) if new else self.table.currentRow()
        if i < 0:
            raise ValueError('请选择要编辑的交互')
        dialog = PairEditor(self, None if new else rows[i])
        if dialog.exec():
            if new:
                rows.insert(i, dialog.row)
            else:
                rows[i] = dialog.row
            self.set_scene(sim.scenario(self.name.text(), rows))
            self._mark_modified()
            self.table.selectRow(i)

    def remove_row(self):
        i = self.table.currentRow()
        if i < 0 or len(self.device.rows) == 1:
            raise ValueError('请选中一轮交互，场景至少保留一轮')
        value = self.scene()
        value['exchanges'].pop(i)
        self.set_scene(value)
        self._mark_modified()

    def select_capture(self, records):
        if not sim.channels(records):
            raise ValueError('没有串口数据。请先到通用协议页录制串口收发并停止录制。')
        dialog = CaptureRange(self, records)
        if dialog.exec():
            self._replace_scene(sim.from_capture(records, dialog.channel.currentText(),
                                                 first=dialog.first.value(), last=dialog.last.value()))

    def import_recording(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入通用协议录制', '', 'JSONL (*.jsonl)')
        if path:
            self.select_capture(sim.load(path, capture=True))

    def open_scene(self):
        path, _ = QFileDialog.getOpenFileName(self, '打开虚拟串口场景', '', 'JSON (*.json)')
        if path:
            self._replace_scene(sim.load(path))

    def _save(self, title, value):
        path, _ = QFileDialog.getSaveFileName(self, title, '', 'JSON (*.json)')
        if path:
            path = Path(path)
            if not path.suffix:
                path = path.with_suffix('.json')
            if path.suffix.lower() != '.json':
                raise ValueError('请选择新的 JSON 文件')
            saved = write_outputs({path: sim.serialize(value)})[0]
            self.output.appendPlainText('已保存原始收发数据，分享前请检查敏感内容。\n' + saved)
            return saved

    def save_scene(self):
        if self._save('另存虚拟串口场景', self.scene()):
            self._modified = False
            self.name.setToolTip('场景名称')

    def save_task(self):
        self._save('生成离线任务，可在自动化页面打开', sim.make_task(self.scene()))

    def send(self):
        data = bytes.fromhex(self.input.text()) if self.mode.currentIndex() else self.input.text().encode()
        if self.crlf.isChecked():
            data += b'\r\n'
        timeout = self.timeout.value()
        self.last_result = None
        self._summary('试发中', 'accent')
        self.output.appendPlainText('TX  ' + (_display(data) or '等待主动上报'))
        self.start_task(lambda: self.device.exchange(data, timeout, cancel=self._cancel,
                                                    on_rx=lambda b: self.progress.emit('RX  ' + _display(b))))

    def test_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '用当前场景验证串口任务', '', 'JSON (*.json)')
        if path:
            self._run(sim.bind_task(self.scene(), load_task(path)))

    def run_all(self):
        self._run(sim.make_task(self.scene()))

    def _run(self, task):
        self.output.clear()
        self.last_result = None
        self._clear_results()
        self._summary('运行中', 'accent')
        serial = [step['id'] for step in task['steps'] if step['type'] == 'serial']
        self._step_rows = {key: i for i, key in enumerate(serial)}

        def show(event):
            if event['step_id'] and event['state'] in _STATES:
                self.step_state.emit(event['step_id'], event['state'])
                if event['state'] == 'step_start':
                    self.progress.emit('正在模拟 · ' + event['step_id'])
        runner = TaskRunner(self.owner._log_dir, cancel=self._cancel, on_step=show)
        self.start_task(lambda: runner.run(task))

    def on_result(self, result, error):
        if error:
            self._summary('已取消' if self._cancel.is_set() else '未完成',
                          'warn' if self._cancel.is_set() else 'error')
            self.output.appendPlainText(error)
            self._busy_changed()
            return
        self.last_result = result
        if 'steps' in result:
            events = {'reply': '收到回包', 'timeout': '超时', 'disconnect': '断线'}
            sent = received = passed = elapsed = 0
            for step in result['steps']:
                info = step.get('result', {})
                detail = step.get('error') or events.get(info.get('event'), '')
                if 'chunks' in info:
                    if info.get('event') in ('timeout', 'disconnect') and step['status'] == 'passed':
                        detail = '按预期' + detail
                    detail += f" · {info['chunks']} 包 · {info['elapsed_ms']:.1f} ms"
                    sent += info.get('sent_bytes', 0)
                    received += info.get('received_bytes', 0)
                    elapsed += info['elapsed_ms']
                if step['type'] == 'serial':
                    passed += int(step['status'] == 'passed')
                self.output.appendPlainText(f"{step['id']} · {_STATES[step['status']]}  {detail}")
            status = result['status']
            summary = (f"串口验证 {passed}/{len(self._step_rows)} 通过    ·    TX {sent} B    ·    "
                       f"RX {received} B    ·    收发耗时 {elapsed:.1f} ms")
            self._summary(_STATES[status], STATE_TONES[status], summary)
            self.output.appendPlainText(f"模拟结果 · {_STATES[status]}")
        else:
            event = dict(reply='收到回包', timeout='等待超时', disconnect='设备断开')[result['event']]
            detail = f"{result['chunks']} 包 · {result['elapsed_ms']:.1f} ms"
            tone = dict(reply='rx', timeout='warn', disconnect='error')[result['event']]
            self._summary(event, tone, f"RX {len(result['data'])} B    ·    {detail}")
            self.output.appendPlainText(f"{event} · {detail}")
            self._next()
